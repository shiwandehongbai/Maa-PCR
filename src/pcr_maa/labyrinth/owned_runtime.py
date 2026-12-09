"""One GUI-owned Labyrinth session, with memory-only login and explicit Stop.

No SDK state is shared with the read-only synchronization client or diagnostic
processes. Protocol and Maa phases are composed by ProtocolAcquisitionPort.
"""
import contextlib
import io
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4
from .config import GUILD_IDS, Settings, valid_guild_id


_INFERENCE_SELECTION = re.compile(
    rb'^\[[0-9.: -]+\]\[INF\]\[Px([0-9]+)\]\[Tx[0-9]+\]'
    rb'\[(Inference|ONNX)ResMgr\.cpp\]\[L[0-9]+\]\[MaaNS::ResourceNS::\2ResMgr::use_(cpu|directml|webgpu)\]'
    rb'(?: Using (DML|WebGPU) execution provider with device_id -?[0-9]+)?[ \t]*\r?\n', re.MULTILINE)


def _selected_inference_backend(trace):
    # shortcut: provider selection is logged at startup, revisit this bound if setup lines move later.
    try:
        with trace.open('rb') as stream:
            startup = stream.read(128 * 1024)
    except OSError:
        return None
    selected = None
    pid = str(os.getpid()).encode('ascii')
    labels = {(b'cpu', None): 'CPU', (b'directml', b'DML'): 'DirectML', (b'webgpu', b'WebGPU'): 'WebGPU'}
    for source_pid, _, method, provider in _INFERENCE_SELECTION.findall(startup):
        if source_pid == pid:
            selected = labels.get((method, provider or None), selected)
    return selected


class ConfigurationError(ValueError):
    pass


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ConfigurationError('duplicate_configuration_key')
        value[key] = item
    return value


@dataclass(repr=False)
class OwnedRequest:
    settings: Settings
    account_id: int | None
    connection: dict
    username: str = field(repr=False)
    password: str = field(repr=False)
    keep_old_run: bool = False
    server: str = 'cn-bilibili'
    cpu_only: bool = False
    webgpu: bool = False
    skip_join_animation_setup: bool = False
    access_mode: str = 'protocol'

    def clear(self):
        self.username = self.password = ''


def parse_request(value):
    has_credentials = type(value) is dict and 'credentials' in value
    credentials = value.pop('credentials', None) if type(value) is dict else None
    try:
        if (type(value) is not dict or set(value) - {'version', 'settings', 'account_id', 'connection', 'keep_old_run', 'server', 'cpu_only', 'webgpu', 'skip_join_animation_setup', 'access_mode'}
                or not {'version', 'settings', 'connection'} <= set(value)
                or type(value['version']) is not int or value['version'] != 1):
            raise ConfigurationError('invalid_configuration')
        access_mode = value.get('access_mode', 'protocol')
        account = value.get('account_id')
        if access_mode not in ('screen', 'protocol') or not (
                (type(account) is int and 0 < account <= 2**63-1)
                or (access_mode == 'screen' and 'account_id' not in value)):
            raise ConfigurationError('invalid_configuration')
        keep_old_run = value.get('keep_old_run', access_mode == 'screen')
        cpu_only = value.get('cpu_only', False)
        webgpu = value.get('webgpu', False)
        skip_join_animation_setup = value.get('skip_join_animation_setup', False)
        if (type(keep_old_run) is not bool or type(cpu_only) is not bool or type(webgpu) is not bool
                or type(skip_join_animation_setup) is not bool or (cpu_only and webgpu)):
            raise ConfigurationError('invalid_configuration')
        settings = Settings.parse(value['settings'])
        from .servers import get_server
        server = get_server(value.get('server','cn-bilibili')).server_id
        from ..device import validate_connection
        connection = validate_connection(value['connection'])
        if access_mode == 'screen':
            if (has_credentials or settings.reroll or not keep_old_run
                    or settings.policy.area3_bosses or settings.policy.area5_bosses):
                raise ConfigurationError('invalid_configuration')
            return OwnedRequest(settings, account, connection, '', '', keep_old_run, server, cpu_only, webgpu,
                                skip_join_animation_setup=skip_join_animation_setup, access_mode='screen')
        if (type(credentials) is not dict or set(credentials) != {'username', 'password'}
                or type(credentials['username']) is not str or not 0 < len(credentials['username']) <= 512
                or type(credentials['password']) is not str or not 0 < len(credentials['password']) <= 4096
                or any(c in credentials['username'] for c in '\r\n\x00')
                or '\x00' in credentials['password']):
            raise ConfigurationError('invalid_configuration')
        return OwnedRequest(settings, value['account_id'], connection,
                            credentials['username'], credentials['password'], keep_old_run, server, cpu_only, webgpu,
                            skip_join_animation_setup=skip_join_animation_setup)
    except (KeyError, TypeError, ValueError):
        raise ConfigurationError('invalid_configuration') from None
    finally:
        if type(credentials) is dict:
            credentials.clear()


class Discard(io.TextIOBase):
    def write(self, value):
        return len(value)
    def flush(self):
        pass


class StopSignal:
    """Stop revokes the owner; pause waits only between settled operations."""
    def __init__(self, stream, emit=lambda value:None, *, response_interval_ms=300):
        self.stream = stream
        self.emit = emit
        self.response_interval_ms = response_interval_ms
        self.event = threading.Event()
        self.callbacks = []
        self.lock = threading.RLock()
        self.finished = False
        self.transaction_thread = None
        self.transaction_depth = 0
        self.condition = threading.Condition(self.lock)
        self.owner_thread = threading.get_ident()
        self.pause_requested = False
        self.pause_started = None
        self.paused_seconds = 0.0
        self.last_observation = -float('inf')
        self.diagnostics = None
        self.thread = threading.Thread(target=self._read, daemon=True,
                                       name='labyrinth-owner-stop')

    def start(self):
        self.thread.start()

    def __call__(self):
        with self.lock:
            return self.event.is_set() and self.transaction_thread != threading.get_ident()

    def now(self):
        with self.lock:
            return (self.pause_started if self.pause_started is not None else time.monotonic()) - self.paused_seconds

    def set_paused(self, value):
        with self.condition:
            if self.finished or self.event.is_set():return
            self.pause_requested = value
            self.condition.notify_all()

    def checkpoint(self):
        # Native callbacks may run on a different thread while their owner waits.
        if threading.get_ident() != self.owner_thread:return
        with self.condition:
            if self.transaction_depth or self.event.is_set() or not self.pause_requested:return
            # Finish the protocol request before pausing its wall-clock timeout.
            import asyncio
            try:asyncio.get_running_loop()
            except RuntimeError:pass
            else:return
            self.pause_started = time.monotonic()
            if self.diagnostics is not None:
                try:self.diagnostics.capture_state('paused')
                except Exception:pass
            try:
                self.emit(dict(kind='control',state='paused'))
                while self.pause_requested and not self.event.is_set():
                    self.condition.wait(.1)
            finally:
                self.paused_seconds += time.monotonic()-self.pause_started
                self.pause_started = None
            if not self.event.is_set():
                if self.diagnostics is not None:
                    try:self.diagnostics.capture_state('ready')
                    except Exception:pass
                self.emit(dict(kind='control',state='running'))

    def before_dispatch(self, tasker, entry):
        self.checkpoint()
        if self():
            from .batch import BatchStopped
            raise BatchStopped('stopped')
        node = tasker.resource.get_node_data(entry)
        if type(node) is not dict:return
        action=node.get('action')
        kind=action.get('type') if type(action) is dict else action
        if kind!='DoNothing' or node.get('next'):return
        # Pace observation starts; input nodes retain their calibrated timing.
        interval = self.response_interval_ms/1000
        target = self.last_observation+interval
        while self.now() < target:
            self.checkpoint()
            if self():
                from .batch import BatchStopped
                raise BatchStopped('stopped')
            from .. import native
            if self.now() >= native.RUN_DEADLINE.get():break
            self.event.wait(min(.05, max(0,target-self.now())))
        if node.get('rate_limit')!=self.response_interval_ms:
            if not tasker.resource.override_pipeline({entry:dict(rate_limit=self.response_interval_ms)}):
                raise RuntimeError('response_interval_configuration_failed')
        self.last_observation = self.now()

    @contextlib.contextmanager
    def defer(self):
        # Finish the already-started input and persist its ACK before cancelling it.
        from .batch import BatchStopped
        self.checkpoint()
        with self.lock:
            if self.event.is_set() and not self.transaction_depth:
                raise BatchStopped('stopped')
            self.transaction_thread = threading.get_ident()
            self.transaction_depth += 1
        try:
            yield
        finally:
            with self.lock:
                self.transaction_depth -= 1
                if not self.transaction_depth:
                    self.transaction_thread = None
                callbacks = tuple(self.callbacks) if not self.transaction_depth and self.event.is_set() else ()
            for callback in callbacks:
                try: callback()
                except Exception: pass

    def on_stop(self, callback):
        with self.lock:
            self.callbacks.append(callback)
            stopped = self.event.is_set() and not self.transaction_depth
        if stopped:
            callback()

    def request(self):
        with self.lock:
            if self.finished or self.event.is_set():
                return
            self.event.set()
            self.condition.notify_all()
            callbacks = () if self.transaction_depth else tuple(self.callbacks)
        for callback in callbacks:
            try:
                callback()
            except Exception:
                pass

    def _read(self):
        try:
            while True:
                line=self.stream.readline(257)
                if not line or len(line)>256:break
                value=json.loads(line,object_pairs_hook=unique_object)
                if type(value) is not dict or set(value)!={'kind'}:break
                if value['kind']=='pause':self.set_paused(True)
                elif value['kind']=='resume':self.set_paused(False)
                else:break
        except Exception:
            pass
        self.request()

    def finish(self):
        with self.condition:
            self.finished = True
            self.pause_requested = False
            self.condition.notify_all()
            self.callbacks.clear()


def _valid_guild_counts(completed):
    return type(completed) is dict and all(
        (valid_guild_id(guild) or type(guild) is str and guild in GUILD_IDS)
        and type(count) is int and 0 <= count <= 999
        for guild, count in completed.items())


def public_result(value):
    outcome = value.get('outcome', 'adapter_failed') if type(value) is dict else 'adapter_failed'
    if type(outcome) is not str or re.fullmatch(r'[a-z][a-z_]{0,95}', outcome) is None:
        outcome = 'adapter_failed'
    result = dict(kind='result', outcome=outcome,
                  batch_complete=outcome == 'complete' and value.get('batch_complete') is True)
    completed = value.get('completed') if type(value) is dict else None
    if _valid_guild_counts(completed):
        result['completed'] = completed
    return result


class OwnedRuntime:
    def __init__(self, request, stop, emit, *, root=None):
        from .timing import Timings
        self.request, self.stop, self.emit = request, stop, emit
        self.root = Path(root or Path(__file__).resolve().parents[3])
        self.client = self.port = self.tasker = self.controller = self.native_timings = None
        self.ocr_diagnostics = None
        self.ocr_success = False
        # animation_setting.ensure_animation_off() result: when the local pref /
        # root path cannot confirm "不播放" the in-run UI fallback is armed later.
        self.animation_setting_status = None
        self.run_id = uuid4().hex
        self.timings = Timings()
        self.diagnostics = self.database = None
        self.database_token = None

    def _database_progress(self, value):
        status=value.get('status')
        if status=='updated':self._log('游戏数据库已更新，下次任务将使用新数据。')
        elif status=='failed':self._log('游戏数据库更新未完成，本次继续使用已验证的数据。')

    def _checkpoint(self):
        from .batch import BatchStopped
        checkpoint=getattr(self.stop,'checkpoint',None)
        if callable(checkpoint):checkpoint()
        if self.stop():
            raise BatchStopped('stopped')

    def _cancel(self):
        # Client.close cancels its sole active asyncio task through its loop.
        # The Runner itself is closed only by its owning main thread in finally.
        if self.client is not None:
            self.client.close()
        if self.tasker is not None:
            self.tasker.post_stop()

    def _log(self, text):
        """Live owner trace for the GUI log panel; never a result channel.

        Display only: a failed delivery is dropped here so a trace line can
        never replace a business result or a settled ledger entry.
        """
        if type(text) is not str:
            return
        text = ' '.join(text.split())[:512]
        if not text:
            return
        try:
            self.emit(dict(kind='log', text=text))
        except Exception:
            pass

    def _progress(self, value):
        stage = value.get('stage')
        stage = {'map':'moving','move_confirmation':'moving',
            'normal_challenge':'team','ex_challenge':'team','boss_challenge':'team',
            'normal_team':'team','boss_team':'team','battle_win':'reward',
            'boss_summary':'reward','score_result':'reward','final_clear':'reward',
            'free_role_reward':'reward','clear_congratulations':'reward','clear_character_summary':'reward',
            'clear_reward_animation':'reward','clear_chest_animation':'reward','role_reward':'reward','relic_reward':'reward','link_reward':'reward',
            'joined':'reward','event':'playing'}.get(stage,stage)
        if stage in self.timings.labels['business_phase']:
            if self.diagnostics is not None:
                try:
                    if stage in ('connecting','ready'):self.diagnostics.capture_state(stage)
                except Exception:pass
            self.timings.transition(stage)
            result = dict(kind='progress',stage=stage)
            completed=value.get('completed')
            if _valid_guild_counts(completed):
                result['completed']=completed
            self.emit(result)

    def _authenticate(self,binding):
        self.port._run(self.client.login,binding.account_id)

    def _run_batch(self, binding, journal):
        from .batch import Batch
        return Batch(self.request.settings,self.port,journal,binding,
                     stopped=self.stop,progress=self._progress,log=self._log,resume=True,
                      clock=self.stop.now if hasattr(self.stop,'now') else time.monotonic,
                     keep_old_run=self.request.keep_old_run,
                     require_fresh_start=not self.request.keep_old_run,
                     animation_setting_off=self.animation_setting_status in ('already_off','fixed')).run()

    def _prepare_restart(self, journal):
        from .restart import prepare_restart
        prepare_restart(self.request, self.port, journal, self.stop, self._progress)

    def _run_screen(self, server, area):
        from .batch import BatchStopped
        from .screen_port import ScreenGamePort
        from .screen_run import run_screen_batch, store_directory
        from .screen_run_store import ScreenRunStore
        from .decision_client import ScreenDecisionClient
        settings = self.request.settings
        expected_id = str(self.request.account_id is not None).lower()
        self._log(f'运行请求 access_mode=screen, has_credentials=false, has_expected_account_id={expected_id}')
        self._progress(dict(stage='recovering'))
        screen = ScreenGamePort(self.tasker, settings, server, self.stop, timings=self.timings)
        screen.master_directory = self.database.directory
        try:
            from .screen_link_navigation import prepare_identity_navigation
            from .screen_event_navigation import prepare_event_identity_navigation
            from .screen_relic_offer_resume import read_context as read_relic_offer_context
            from .screen_relic_reward_navigation import prepare_relic_identity_navigation
            serial = self.request.connection['serial']
            directory = store_directory(area, server, serial)
            link_navigation = prepare_identity_navigation(screen, directory, server, serial, self._checkpoint)
            event_navigation = prepare_event_identity_navigation(screen, directory, server, serial,
                                                                self._checkpoint, app_root=self.root)
            relic_navigation = prepare_relic_identity_navigation(screen, directory, server, serial, self._checkpoint)
            screen.relic_offer_context = read_relic_offer_context(directory, server, serial)
            from .screen_account import read_formation_continuation
            continuation = read_formation_continuation(screen, self.root, directory, server, serial,
                                                       expected_account=self.request.account_id)
            account = continuation['binding']['account_id'] if continuation else screen.read_account_id()
            if (type(account) is not int or not 0 < account <= 2**63-1
                    or self.request.account_id is not None and self.request.account_id != account):
                raise BatchStopped('screen_account_unverified')
            binding = dict(server=server, device=serial, account_id=account)
            store = ScreenRunStore(directory, binding, settings.payload(),
                                   reconcile_joined_only=True)
            if continuation and (continuation['binding'] != store.binding or continuation['run_id'] != store.run_id
                    or continuation['revision'] != store.revision or store.finished
                    or (store.pending or {}).get('id') != continuation['operation_id']
                    or store.reconcile_only or store.goal_switch):
                raise BatchStopped('screen_old_run_resume_unknown')
            if store.reconcile_only or store.goal_switch:
                from .screen_goal_switch import goal_switch_evidence_ready, switch_after_manual_exit
                if goal_switch_evidence_ready(self.root, store):
                    self._log('已核对玩家 ID，正在用原运行记录核对加入角色和无报酬撤退结果。')
                    self._progress(dict(stage='recovering'))
                    switch_after_manual_exit(screen, store, binding, app_root=self.root,
                                             checkpoint=self._checkpoint)
                    self._log('已核对原局无报酬撤退和返还的通行证，原局已归档，将按本次公会和难度开始。')
                elif store.goal_switch:
                    raise BatchStopped('screen_other_goal_active')
            if store.reconcile_only:
                from .config import Settings
                settings = Settings.parse(store.saved_settings)
                screen.settings = settings
            paid_home = None
            move_home = None
            joined_home = None
            grant_home = None
            link_home = None
            event_home = None
            relic_home = None
            relic_reward_home = None
            shop_exit_home = None
            inventory_home = None
            unissued_move_trace = None
            if not store.finished:
                restore_map_history = getattr(screen, 'restore_map_history', None)
                if restore_map_history is not None:
                    restore_map_history(self.root, store, self._checkpoint)
                recovery = None
                if not continuation:
                    from .screen_move_resume import validate_unissued_move_home

                    if store.stopped_move_recovery_ready():
                        from .screen_unissued_move_trace import read_stopped_move

                        unissued_move_trace = read_stopped_move(self.root, store, binding, checkpoint=self._checkpoint)
                    restore_options = {'stopped_move': True} if unissued_move_trace is not None else {}
                    recovery = screen.restore_after_identity(store.state, store.pending, **restore_options)
                if recovery is not None and 'paid_departure_home' in recovery:
                    paid_home = recovery['paid_departure_home']
                elif recovery is not None and 'restored_move_home' in recovery:
                    move_home = recovery['restored_move_home']
                    if (unissued_move_trace is None
                            and validate_unissued_move_home(store.state, store.pending, move_home)):
                        from .screen_unissued_move_trace import read_unissued_move
                        unissued_move_trace = read_unissued_move(self.root, store, binding, checkpoint=self._checkpoint)
                elif recovery is not None and 'joined_home' in recovery:
                    joined_home = recovery['joined_home']
                elif recovery is not None and 'grant_home' in recovery:
                    grant_home = recovery['grant_home']
                elif recovery is not None and 'link_home' in recovery:
                    link_home = recovery['link_home']
                elif recovery is not None and 'event_home' in recovery:
                    event_home = recovery['event_home']
                elif recovery is not None and 'relic_home' in recovery:
                    relic_home = recovery['relic_home']
                elif recovery is not None and 'relic_reward_home' in recovery:
                    relic_reward_home = recovery['relic_reward_home']
                elif recovery is not None and 'shop_exit_home' in recovery:
                    shop_exit_home = recovery['shop_exit_home']
                elif recovery is not None and 'inventory_home' in recovery:
                    inventory_home = recovery['inventory_home']
                elif recovery is not None and 'difficulty_home' in recovery:
                    from .screen_guild_resume import reconcile_reopened_difficulty
                    reconcile_reopened_difficulty(store, recovery)
                    self._log('已核对通行证和公会列表，难度仍是上次看到的数值，将重新打开难度选择。')
                elif recovery is not None:
                    from .screen_guild_resume import reconcile_reopened_guild
                    resolution = reconcile_reopened_guild(store, recovery)
                    if resolution == 'observed_progress':
                        self._log('重新打开公会列表后已看到上次翻页的方向进展，通行证数量与原账一致。')
                    else:
                        self._log('重新打开的公会列表已归位，通行证数量与原账一致，将从当前可见公会重新定位。')
            run_directory = area / 'runs' / self.run_id
            observe_frame = None
            if os.environ.get('PCR_LABYRINTH_SCREEN_FRAMES') == '1':
                from .screen_frames import ScreenFrames
                observe_frame = ScreenFrames(run_directory/'screen-frames', self.controller, self._log).observe
            with ScreenDecisionClient.for_repository(self.root, run_directory=run_directory,
                    refresh_min_balance=settings.strategy.refresh_min_balance) as decision:
                self._log('已接回上一进程核对过的原局，继续当前任务。' if continuation else
                          '开始免协议常规局，已核对游戏内玩家 ID 和本机原账。')
                self._progress(dict(stage='ready'))
                return run_screen_batch(screen, decision, store, settings, account_id=account,
                    checkpoint=self._checkpoint, clock=self.stop.now, progress=self._progress, log=self._log,
                    observe_frame=observe_frame, paid_departure_home=paid_home,
                    restored_move_home=move_home, current_binding=binding,
                    restored_joined_home=joined_home, restored_grant_home=grant_home,
                    link_navigation=link_navigation, restored_link_home=link_home,
                    event_navigation=event_navigation, restored_event_home=event_home,
                    restored_relic_home=relic_home, restored_shop_exit_home=shop_exit_home,
                    relic_navigation=relic_navigation, restored_relic_reward_home=relic_reward_home,
                    restored_inventory_home=inventory_home, unissued_move_trace=unissued_move_trace,
                    reconcile_only=store.reconcile_only, initial_map=(continuation or {}).get('observed'),
                    **({'event_join_followup': continuation['event_join_followup']}
                       if continuation and 'event_join_followup' in continuation else {}))
        finally:
            close = getattr(screen, 'close', None)
            if close is not None:
                close()

    def _prepare_ocr(self):
        """Run the first inference before login or any business wait/input."""
        import cv2
        import numpy as np
        from maa.pipeline import JOCR, JRecognitionType
        from .. import native
        from .batch import BatchStopped
        self._checkpoint()
        deadline = min(native.active_now() + 30, native.RUN_DEADLINE.get())
        sample = np.full((64, 192, 3), 255, np.uint8)
        cv2.putText(sample, 'PCR', (15, 48), cv2.FONT_HERSHEY_SIMPLEX,
                    1.5, (0, 0, 0), 3, cv2.LINE_AA)
        if native.active_now() >= deadline:
            raise BatchStopped('runtime_resources_timeout')
        # Recognition-only API uses this synthetic image, never the controller.
        job = self.tasker.post_recognition(JRecognitionType.OCR,
            JOCR(expected=['^PCR$'], roi=(0, 0, 192, 64), threshold=.8), sample)
        while not job.done:
            self._checkpoint()
            if native.active_now() >= deadline:
                raise BatchStopped('runtime_resources_timeout')
            time.sleep(.05)
        self._checkpoint()
        if native.active_now() >= deadline:
            raise BatchStopped('runtime_resources_timeout')
        if not job.succeeded:
            raise BatchStopped('runtime_ocr_preparation_failed')

    def _finish_timings(self):
        try:
            if self.native_timings is not None:self.native_timings.finish_native_trace()
        except Exception:
            # Performance evidence must not replace a completed business result.
            self.timing_collection = 'incomplete'
        finally:
            try:self.timings.transition(None)
            except Exception:self.timing_collection = 'incomplete'

    def _prepare_animation_setting(self, server):
        """Best-effort local client option; never fail the Labyrinth task.

        The option only exists in the client SharedPreferences.  Reading it and
        changing it need the device ADB root; stopping the client first keeps
        Unity from overwriting the file from memory.  The client is started
        later by MaaGamePort, so no launch happens here.
        """
        if self.request.skip_join_animation_setup:
            self.animation_setting_status = 'skipped'
            self._log('已按当前账号设置跳过自动关闭角色加入动画。')
            return
        from .animation_setting import ensure_animation_off
        try:
            self.animation_setting_status = ensure_animation_off(
                self.request.connection['adb_path'],
                self.request.connection['serial'],
                server.package,
                log=self._log,
                stopped=self.stop,
                before_apply=lambda: self._progress(dict(stage='animation_apply')),
            )
        except Exception:
            self.animation_setting_status = 'error'
            self._log('检查黎明界角色加入动画时出错；建议在游戏内手动关闭，任务继续。')

    def run(self):
        if self.stop():return dict(outcome='stopped',batch_complete=False)
        self._progress(dict(stage='dependencies'))
        from .batch import Batch, Binding, BatchStopped
        from ..preset_execution import Journal
        from .timing import NativeTimings
        from .. import native, player_log
        from maa.controller import AdbController
        from maa.tasker import Tasker
        from maa.define import MaaAdbScreencapMethodEnum, MaaAdbInputMethodEnum
        self._progress(dict(stage='ledger'))
        area = self.root/'.runtime/labyrinth-work'
        from .servers import get_server
        server=get_server(self.request.server).server_id
        journal = Journal(area/'ledger' if server=='cn-bilibili' else area/'servers'/server/'ledger')
        # A second explicit owner cannot authenticate or use the controller
        # while this invocation is alive, even before the transaction lock.
        lease = Journal(area/'owner-lock')
        self.stop.on_stop(self._cancel)
        try:
            with lease.locked():
                self._checkpoint()
                recovery = Journal(journal.directory/'restart')
                if self.request.access_mode == 'screen':
                    from .screen_run import check_protocol_journal
                    with journal.locked(), recovery.locked():
                        check_protocol_journal(journal)
                        check_protocol_journal(recovery)
                else:
                    from .screen_run import store_directory
                    from .screen_run_store import screen_in_flight
                    serial = self.request.connection['serial']
                    if screen_in_flight(store_directory(area, server, serial)):
                        raise BatchStopped('screen_pending_readback_unknown')
                    with journal.locked():
                        from .restart import pending_intent
                        target_binding = Binding(self.request.account_id, serial)
                        pending_intent(journal, target_binding)
                    with recovery.locked():
                        retiring = pending_intent(recovery, target_binding)
                        if retiring is not None and retiring['operation'] != 'restart_retire':
                            raise BatchStopped('restart_records_invalid')
                # Import the complete adapter before allocating a device/client.
                # A partially assembled checkout reports a missing component.
                self._checkpoint()
                self._progress(dict(stage='adapters'))
                from .scene import MaaSceneRuntime
                from .autoplay import AutoplayRunner
                if not callable(getattr(MaaSceneRuntime,'observe',None)) or not callable(getattr(AutoplayRunner,'play',None)):
                    raise BatchStopped('runtime_components_missing')
                self._checkpoint()
                if self.request.access_mode != 'screen':
                    self._progress(dict(stage='animation_probe'))
                    self._prepare_animation_setting(get_server(server))
                self._checkpoint()
                self._progress(dict(stage='local_cache'))
                native.RUNTIME=area/'runs'/self.run_id/'native'
                trace=native.RUNTIME/'maa/maafw.log'
                from .diagnostics import RuntimeDiagnostics
                from ..character.facts import validate_unit_facts
                from ..database.common_cn import DATABASE_SNAPSHOT
                from ..database.common_cn import DatabaseCache
                try:
                    self.diagnostics=RuntimeDiagnostics(area/'runs'/self.run_id/'diagnostics')
                    self.timings.attach_diagnostics(self.diagnostics)
                    self.diagnostics.start()
                    self.stop.diagnostics=self.diagnostics
                except Exception:
                    self.diagnostics=None
                self.database=DatabaseCache(self.root, validator=validate_unit_facts)
                self.database_token=DATABASE_SNAPSHOT.set(self.database.snapshot())
                if self.request.settings.strategy.auto_database_update:
                    self.database.start_update(self._database_progress)
                self._checkpoint()
                self._progress(dict(stage='resources'))
                try:resource=native.load_resource(self.root/'assets/resource', cpu_only=self.request.cpu_only,
                                                 webgpu=self.request.webgpu)
                except native.InferenceDeviceError:
                    player_log.text('文字识别初始化失败（resources）：MaaFramework 未接受推理设置。')
                    raise BatchStopped('runtime_ocr_preparation_failed') from None
                except TimeoutError:raise BatchStopped('runtime_resources_timeout') from None
                from maa.library import Library
                try:
                    version=Library.version()  # Resource loading above has already bound the SDK.
                except Exception:
                    version=None
                if type(version) is str and re.fullmatch(r'v?[0-9]{1,3}(?:\.[0-9]{1,3}){2}',version):
                    player_log.text(f'MaaFramework 版本：{version}。')
                backend=_selected_inference_backend(trace)
                player_log.text(f'MaaFramework 选用的推理后端：{backend or "未确认"}。')
                self._checkpoint()
                connection=self.request.connection
                self._progress(dict(stage='connecting'))
                from ..capture_performance import begin_capture_report, finish_capture_report
                # Android 14+ `screencap` prints a multi-display warning to
                # stderr when no display id is given; adb's non-PTY shell merges
                # device stderr into the capture stream, corrupting the PNG/gzip
                # that Maa decodes. Drop that stderr on the device side.
                capture_config={'command': {
                    'ScreencapEncode': ['{ADB}', '-s', '{ADB_SERIAL}', 'exec-out', 'screencap -p 2>/dev/null'],
                    'ScreencapRawWithGzip': ['{ADB}', '-s', '{ADB_SERIAL}', 'exec-out', 'screencap 2>/dev/null | gzip -1']}}
                display_binding = dict(basis='default_screen_only', logical=0, physical=None)
                if self.request.access_mode == 'screen':
                    from ..device import fixed_config
                    from .screen_display import discover_display
                    try:
                        logical, physical = discover_display(connection, server)
                    except BatchStopped:
                        player_log.text('未能核对游戏所在的屏幕。请将所选国服游戏切到前台后重新开始。')
                        raise
                    if physical != '0':
                        capture_config = fixed_config(logical, physical, preset_list=True)
                    display_binding = dict(basis='foreground_game_display', logical=logical, physical=physical)
                    player_log.text(f'黎明界游戏画面已绑定：输入屏 {logical}，截图屏 {physical}。')
                    self._checkpoint()
                capture_report=begin_capture_report(self.root,self.run_id,trace,
                    options=capture_config,serial=connection['serial'],display_binding=display_binding)
                self.controller=AdbController(connection['adb_path'],connection['serial'],
                    MaaAdbScreencapMethodEnum.Encode | MaaAdbScreencapMethodEnum.RawWithGzip,
                    MaaAdbInputMethodEnum.AdbShell,config=capture_config)
                if not self.controller.set_screenshot_target_short_side(720):
                    raise BatchStopped('controller_configuration_failed')
                try:connected=native.wait_job(self.controller.post_connection(),seconds=30).succeeded
                except TimeoutError:raise BatchStopped('controller_connection_timeout') from None
                finally:
                    capture=finish_capture_report(capture_report)
                    method=(capture or {}).get('actual_backend')
                    if method in ('Encode','RawWithGzip'):
                        player_log.text(f'ADB 选用的截图方式：{method}。')
                if not connected:
                    raise BatchStopped('controller_connection_failed')
                self._checkpoint()
                self.tasker=Tasker()
                if not self.tasker.bind(resource,self.controller) or not self.tasker.inited:
                    raise BatchStopped('controller_connection_failed')
                self.tasker._labyrinth_diagnostics=self.diagnostics
                self._progress(dict(stage='ocr_warmup'))
                try:
                    self._prepare_ocr()
                finally:
                    if backend is None:
                        backend=_selected_inference_backend(trace)
                        if backend is not None:
                            player_log.text(f'MaaFramework 选用的推理后端：{backend}。')
                self._progress(dict(stage='ocr_ready'))
                timings=self.timings
                self.native_timings=NativeTimings(self.tasker,self.controller,timings,
                    trace_path=trace)
                from ..ocr_diagnostics import FailureDiagnostics, fingerprints
                try:
                    self.ocr_diagnostics=FailureDiagnostics(native.ROOT/'.runtime/ocr-failures',
                        self.run_id, 'labyrinth', fingerprints(native.RESOURCE)).attach(self.tasker)
                except Exception:
                    pass
                if self.request.access_mode == 'screen':
                    result = self._run_screen(server, area)
                    self.ocr_success = result.get('batch_complete') is True
                    self._finish_timings()
                    return result
                from .protocol import LabyrinthClient
                from .acquisition import ProtocolAcquisitionPort
                from .captcha import HumanCaptcha
                from .owner_messages import captcha_message
                from .game_port import MaaGamePort
                self._progress(dict(stage='authenticating'))
                from .app_version import read_installed_version
                app_version=read_installed_version(self.controller,stopped=self.stop,server=server)
                self._checkpoint()
                self.client=LabyrinthClient(self.request.username,self.request.password,
                    cache_root=self.root,app_version=app_version,server=server,timings=timings,manual_captcha=HumanCaptcha(
                        lambda url,stage:self.emit(captcha_message(url,stage))))
                self.request.clear()
                self._checkpoint()
                binding=Binding(self.request.account_id,connection['serial'])
                self.port=ProtocolAcquisitionPort(self.client,None,binding,stopped=self.stop)
                self.port.timings=timings
                self.port.finish_timings=self._finish_timings
                self.port.game=MaaGamePort(self.tasker,self.port.stamp,server=server,stopped=self.stop,
                    animation_setting=self.animation_setting_status)
                self.client.before_game_login=self.port.game.prepare_protocol_login
                self._authenticate(binding)
                self._checkpoint()
                self._progress(dict(stage='recovering'))
                self._prepare_restart(journal)
                self._checkpoint()
                self._progress(dict(stage='ready'))
                result=self._run_batch(binding,journal)
                self.ocr_success=result.get('batch_complete') is True
                self._finish_timings()
                return result
        except BatchStopped as error:
            if self.timings.phase and error.args in (('runtime_ocr_preparation_failed',),('runtime_resources_timeout',)):
                player_log.text(f'文字识别初始化停止（阶段 {self.timings.phase[0]}）：{error.args[0]}。')
            return dict(outcome=str(error),batch_complete=False)
        except ImportError:
            if self.timings.phase:
                player_log.text(f'黎明界组件导入失败（阶段 {self.timings.phase[0]}）。')
            return dict(outcome='runtime_components_missing',batch_complete=False)
        except Exception as error:
            if self.request.access_mode == 'protocol':
                from .protocol import ProtocolFailure
                if isinstance(error, ProtocolFailure):
                    return dict(outcome=str(error),batch_complete=False)
            kind=type(error).__name__
            if self.timings.phase and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',kind):
                player_log.text(f'黎明界组件异常（阶段 {self.timings.phase[0]}，异常类型 {kind}）。')
            return dict(outcome='adapter_failed',batch_complete=False)
        finally:
            try:self.timings.transition(None)
            except Exception:self.timing_collection = 'incomplete'
            if self.tasker is not None:
                player_log.capture(self.tasker, 'complete' if self.ocr_success else 'stopped')
            self.request.clear()
            if self.ocr_diagnostics is not None:
                try:self.ocr_diagnostics.finish(not self.ocr_success)
                except Exception:pass
            if self.tasker is not None:
                try:
                    native.wait_job(self.tasker.post_stop(),seconds=20)
                except Exception:
                    pass
            if self.native_timings is not None:
                try:self.native_timings.close()
                except Exception:self.timing_collection = 'incomplete'
            try:
                if self.port is not None:self.port.close()
                elif self.client is not None:self.client.close()
            finally:
                if self.diagnostics is not None:
                    try:
                        self.diagnostics.capture_state('stopped')
                        self.diagnostics.close()
                    except Exception:pass
                try:
                    if self.database is not None:self.database.close()
                finally:
                    if self.database_token is not None:
                        from ..database.common_cn import DATABASE_SNAPSHOT
                        DATABASE_SNAPSHOT.reset(self.database_token)
                        self.database_token=None


def run_owned(request, stream, emit, *, runtime_factory=OwnedRuntime):
    strategy=getattr(getattr(request,'settings',None),'strategy',None)
    stop=StopSignal(stream,emit,response_interval_ms=getattr(strategy,'response_interval_ms',300))
    runtime=runtime_factory(request,stop,emit)
    try:
        with contextlib.redirect_stdout(Discard()),contextlib.redirect_stderr(Discard()):
            if sys.platform == 'win32':
                # NumPy's first import can deadlock while another thread reads redirected Windows stdin.
                try:import numpy
                except ImportError:return dict(outcome='runtime_components_missing',batch_complete=False)
            from .. import native
            token=native.RUN_CONTROL.set(stop)
            try:
                stop.start()
                return runtime.run()
            finally:native.RUN_CONTROL.reset(token)
    finally:
        stop.finish()
        request.clear()
