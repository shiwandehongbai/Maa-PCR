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
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from .. import ocr_texts, player_log
from .config import GUILD_IDS, Settings, valid_guild_id
from .routes import SMART_MODE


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
    access_mode: str = 'protocol'
    reconcile_legacy: bool = False
    # 'password' keeps the existing encrypted credentials; 'device' reads the
    # signed-in client's token from the emulator (root required) and carries
    # no password at all.  Bilibili reads its SDK database; 应用宝 exchanges
    # the emulator's WeChat/YSDK state for the channel token.
    token_source: str = 'password'
    # Controller-level screenshot scheme owned by the GUI profile setting. Other
    # profiles that offer the same option save their own value; the request is
    # validated here before any controller is allocated.
    capture_backend: str = 'raw-gzip'
    capture_extras: dict | None = field(default=None, repr=False)

    def __post_init__(self):
        # Old score profiles may still carry the removed keep flag.
        if self.settings.policy.mode == SMART_MODE:
            self.keep_old_run = False

    def clear(self):
        self.username = self.password = ''


def parse_request(value):
    has_credentials = type(value) is dict and 'credentials' in value
    credentials = value.pop('credentials', None) if type(value) is dict else None
    try:
        if (type(value) is not dict or set(value) - {'version', 'settings', 'account_id', 'connection', 'keep_old_run', 'server', 'cpu_only', 'webgpu', 'skip_join_animation_setup', 'access_mode', 'reconcile_legacy', 'token_source', 'capture_backend', 'capture_extras'}
                or not {'version', 'settings', 'connection'} <= set(value)
                or type(value['version']) is not int or value['version'] != 1):
            raise ConfigurationError('invalid_configuration')
        access_mode = value.get('access_mode', 'protocol')
        token_source = value.get('token_source', 'password')
        if type(token_source) is not str or token_source not in ('password', 'device'):
            raise ConfigurationError('invalid_configuration')
        account = value.get('account_id')
        reconcile = value.get('reconcile_legacy', False)
        if (access_mode != 'protocol' or type(reconcile) is not bool
                or type(account) is not int or not 0 < account <= 2**63-1):
            raise ConfigurationError('invalid_configuration')
        keep_old_run = value.get('keep_old_run', False)
        cpu_only = value.get('cpu_only', False)
        webgpu = value.get('webgpu', False)
        # Accept legacy booleans without allowing them to bypass the check.
        skip_join_animation_setup = value.get('skip_join_animation_setup', False)
        if (type(keep_old_run) is not bool or type(cpu_only) is not bool or type(webgpu) is not bool
                or type(skip_join_animation_setup) is not bool or (cpu_only and webgpu)):
            raise ConfigurationError('invalid_configuration')
        settings = Settings.parse(value['settings'])
        from .servers import get_server
        server = get_server(value.get('server','cn-bilibili')).server_id
        from ..device import validate_connection
        from ..device_token import allowed_modes
        connection = validate_connection(value['connection'])
        from .. import capture_backend as capture_scheme
        capture_backend = capture_scheme.validate(value.get('capture_backend', capture_scheme.DEFAULT))
        capture_extras = capture_scheme.validate_extras(capture_backend, value.get('capture_extras'),
                                                        package=get_server(server).package)
        keep_old_run = False  # Account mode never adopts an existing run.
        if token_source == 'device':
            # Every non-Bilibili channel uses the device-token path, and a
            # device request must never carry a password.
            if has_credentials or 'device_token' not in allowed_modes(server):
                raise ConfigurationError('invalid_configuration')
            return OwnedRequest(settings, account, connection, '', '', keep_old_run, server, cpu_only, webgpu,
                                token_source='device',
                                capture_backend=capture_backend, capture_extras=capture_extras, reconcile_legacy=reconcile)
        if 'account_password' not in allowed_modes(server):
            # Only channels configured for account/password login accept it.
            raise ConfigurationError('invalid_configuration')
        if (type(credentials) is not dict or set(credentials) != {'username', 'password'}
                or type(credentials['username']) is not str or not 0 < len(credentials['username']) <= 512
                or type(credentials['password']) is not str or not 0 < len(credentials['password']) <= 4096
                or any(c in credentials['username'] for c in '\r\n\x00')
                or '\x00' in credentials['password']):
            raise ConfigurationError('invalid_configuration')
        return OwnedRequest(settings, value['account_id'], connection,
                            credentials['username'], credentials['password'], keep_old_run, server, cpu_only, webgpu,
                            capture_backend=capture_backend, capture_extras=capture_extras, reconcile_legacy=reconcile)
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


_HISTORY_INTERVAL = 32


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
        self.history_owner = None
        self.history_reads = 0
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
        if tasker is self.history_owner and threading.get_ident() == self.owner_thread:
            self._trim_history(tasker)
        self.last_observation = self.now()

    def _trim_history(self, tasker):
        # Previous run() detached its receipt and failure images. Never clear
        # inside an input transaction or from a nested recognition callback.
        with self.lock:
            if self.transaction_depth or self.event.is_set() or self.finished:
                return
            self.history_reads += 1
            if self.history_reads >= _HISTORY_INTERVAL:
                from ..native import idle_history_clearer
                clear = idle_history_clearer(tasker)
                if clear is not None:
                    self.history_reads = 0
                    clear()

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
            self.history_owner = None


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
        self.exclusive_process = False
        self.ocr_success = False
        self._binding_lock = threading.RLock()
        self._client_plan = self._startup_controller = None
        # animation_setting.ensure_animation_off() result: when the local pref /
        # root path cannot confirm "不播放" the in-run UI fallback is armed later.
        self.animation_setting_status = None
        # DeviceToken read for token_source='device'; cleared on every exit path.
        self.device_token = None
        self.run_id = uuid4().hex
        self.timings = Timings()
        self.diagnostics = None
        self.database_token = None
        self.database_thread = self.database_cancel = None
        # Last business phase reported. The retry loop uses it to keep retries
        # out of any attempt that may already have produced a game operation.
        self.last_stage = None
        self._action_started = False
        self._retry_target = None

    def _enable_protocol_history_limit(self):
        if (self.exclusive_process and isinstance(self.stop, StopSignal)
                and getattr(self.tasker, '_own', False)):
            self.stop.history_owner = self.tasker

    def _database_progress(self, value):
        status=value.get('status')
        if status=='updated':self._log('游戏数据库已更新，下次任务将使用新数据。')
        elif status=='failed':self._log('游戏数据库更新未完成，本次继续使用已验证的数据。')

    def _start_database_update(self):
        if self.database_thread is not None:
            return self.database_thread
        cancel = self.database_cancel or threading.Event()
        self.database_cancel = cancel
        def run():
            from ..database import update_database_sync
            def cancelled():
                return cancel.is_set() or self.stop()
            result = update_database_sync(cancelled=cancelled)
            if not cancelled():
                with contextlib.suppress(Exception):
                    self._database_progress(dict(kind='database', **result))
        self.database_thread = threading.Thread(target=run, name='labyrinth-database-update', daemon=True)
        self.database_thread.start()
        return self.database_thread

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
        with self._binding_lock:
            if self.tasker is not None:
                self.tasker.post_stop()

    def _rebind(self, resource, controller, plan):
        from .. import native
        from .batch import BatchStopped
        with self._binding_lock:
            if self.stop() or native.tasker_blocked(self.tasker):
                raise BatchStopped('stopped')
            try:
                self.native_timings.rebind_controller(resource, controller)
            except RuntimeError as error:
                raise BatchStopped('controller_connection_failed') from error
            self.controller = controller
            self._client_plan = plan

    def _before_client_restart(self, resource):
        # Never ask a display-bound controller to stop the very package it is
        # checking. The original connection is used only for launch and login.
        if self._startup_controller is None:
            return
        previous = self.controller
        self._rebind(resource, self._startup_controller, None)
        self._startup_controller = None
        previous.close()

    def _bind_launched_client(self, resource):
        from .. import capture_backend, mumu_capture, player_log
        from .batch import BatchStopped
        from .client_capture import capture_plan, connect, launched_display

        connection, server = self.request.connection, self.request.server
        backend = getattr(self.request, 'capture_backend', capture_backend.DEFAULT)
        direct = backend == 'emulator-extras'
        if backend == capture_backend.DEFAULT and (server != 'cn-bilibili' or not mumu_capture.local_adb(connection)):
            return
        with self.timings.measure('client_display_binding'):
            display = launched_display(connection, server, self._checkpoint)
            self._checkpoint()
            if not direct and display[0] == 0 and self._client_plan is None:
                return
            plan = capture_plan(connection, server, display, self._checkpoint, protocol=True, backend=backend,
                                extras=getattr(self.request, 'capture_extras', None))
            self._checkpoint()
            if self._client_plan == plan:
                return
            if self._startup_controller is not None:
                self._before_client_restart(resource)
            controller = connect(self.root, self.run_id, self.native_timings.trace_path, connection, plan,
                                 launch_checkpoint=self._checkpoint)
            try:
                self._checkpoint()
                if not direct and launched_display(connection, server, self._checkpoint) != display:
                    raise BatchStopped('screen_display_viewport_unknown')
                previous = self.controller
                self._rebind(resource, controller, plan)
                if direct:
                    self._startup_controller = previous
            except BaseException:
                if direct:
                    controller.close()
                raise
            player_log.text(f'协议已交回游戏，输入屏 {display[0]}，截图屏 {display[1]}。')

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
        if type(stage) is str:
            self.last_stage = stage
        stage = {'map':'moving','move_confirmation':'moving',
            'normal_challenge':'team','ex_challenge':'team','boss_challenge':'team',
            'normal_team':'team','boss_team':'team','battle_win':'reward',
            'boss_summary':'reward','score_result':'reward','final_clear':'reward',
            'free_role_reward':'reward','clear_congratulations':'reward','clear_character_summary':'reward',
            'clear_reward_animation':'reward','clear_chest_animation':'reward','role_reward':'reward','relic_reward':'reward','link_reward':'reward',
            'joined':'reward','event':'playing'}.get(stage,stage)
        if (type(stage) is str and stage not in self._PRE_ACTION_PROGRESS
                and stage not in self._PROTOCOL_ACTION_PROGRESS):
            self._action_started = True
            # Explicit SDK restorations use the retained session, never another password login.
            self.request.clear()
            if self.device_token is not None:
                self.device_token.clear()
                self.device_token = None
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
        load = self.port._run(self.client.login, binding.account_id)
        strategy = self.request.settings.strategy
        if not strategy.use_battle_model or not strategy.fine_simulation or self.request.reconcile_legacy:
            return
        from .calculator_setup import location
        exe = location(self.root)
        if not exe.is_file():
            self._log('未安装 PCRCalculator，本次使用战斗模型和规则。')
            return
        import sqlite3
        try:
            from ..database import DATABASE_SNAPSHOT
            from .calculator_inputs import Training
            from .calculator import Calculator
            database = DATABASE_SNAPSHOT.get()
            training = Training.capture(load, binding.account_id, database, self.client.auth.content_version)
            calculator = self.port.calculator = Calculator(self.root, exe, database, training)
            def refresh(current):
                try:
                    calculator.training = Training.capture(current, binding.account_id, database,
                                                           self.client.auth.content_version)
                except (AttributeError, LookupError, OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
                    calculator.training = None
                    self._log('重新登录后的练度无法核对，本轮使用战斗模型和规则。')
            self.client.refresh_training = refresh
            self._log('精算按账号练度和国服借用标准估算。自动穿戴按可用五星装备预估，不计未确认的词条。')
            if training.notes:
                self._log('精算资料提示，' + '，'.join(training.notes))
        except (ImportError, AttributeError, LookupError, OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
            self._log('计算器练度或资源版本无法核对，本次使用战斗模型和规则。')

    def _run_batch(self, binding, journal):
        from .batch import Batch
        if self.request.settings.policy.mode == SMART_MODE:
            self.port.score_started_at = self._score_started_at
            self.port.score_started_utc = self._score_started_utc
        batch = Batch(self.request.settings,self.port,journal,binding,
                      stopped=self.stop,progress=self._progress,log=self._log,resume=True,
                      clock=self.stop.now if hasattr(self.stop,'now') else time.monotonic,
                      keep_old_run=False,require_fresh_start=True,journal_locked=True,
                      animation_setting_off=self.animation_setting_status in ('already_off','fixed'))
        if not self.request.settings.strategy.use_battle_model:
            return batch.run()
        from .battle_work import BattleWork
        batch.battle_work = BattleWork(getattr(self.port, 'calculator', None))
        try:
            return batch.run()
        finally:
            batch.battle_work.close()

    # Only a transient failure before the game client takes over can be retried
    # inside the same Start. Retiring/opening still belong to the exclusive
    # protocol login session; handoff/playing belong to the game client and
    # cannot be retried without risking a second operation or discarding play.
    _PRE_ACTION_STAGES = frozenset(('authenticating','recovering'))
    _PROTOCOL_ACTION_PROGRESS = frozenset(('retiring','opening'))
    _PRE_ACTION_PROGRESS = frozenset((
        'dependencies','ledger','adapters','token_probe','animation_probe','animation_apply','local_cache',
        'resources','connecting','ocr_warmup','ocr_ready','authenticating','recovering','ready','retrying',
    ))
    _RETRY_LIMIT = 5
    _RETRY_WAIT_SECONDS = 1.0
    # Only failures already classified as transient network/protocol errors
    # may trigger another login. Every other outcome stops this Start after
    # the current attempt.
    _RETRY_TRANSIENT = frozenset(('network_failed', 'network_or_protocol_failed'))

    def _retryable(self, result, reached):
        # Starting another batch here would reset the score spending limits.
        if self.request.settings.policy.mode == SMART_MODE:
            return False
        if result.get('batch_complete') is True:
            return False
        outcome = result.get('outcome')
        if type(outcome) is not str or outcome not in self._RETRY_TRANSIENT:
            return False
        # A retried attempt starts a fresh batch, so only retry while no goal
        # count has moved: no clear can be silently repeated or lost.
        completed = result.get('completed')
        if type(completed) is dict and any(type(v) is int and v > 0 for v in completed.values()):
            return False
        # Once a real ENTER was attempted, its result and remaining retries
        # belong to this batch. A new outer attempt would reset the count or
        # retire an active run whose response was lost at the gateway.
        if self._action_started or getattr(self.port, 'entry_started', False) is True:
            return False
        if reached:
            # Batch has not reported its first opening stage yet: only read-only
            # server checks happened, so a transient failure is still safe.
            return (self.last_stage == 'ready'
                    or self.last_stage in self._PROTOCOL_ACTION_PROGRESS)
        return (self.last_stage in self._PRE_ACTION_STAGES
                or self.last_stage in self._PROTOCOL_ACTION_PROGRESS)

    def _wait_retry(self):
        end = time.monotonic() + self._RETRY_WAIT_SECONDS
        while time.monotonic() < end:
            if self.stop():
                return False
            time.sleep(.1)
        return not self.stop()

    def _protocol_attempt(self, server, journal, resource):
        """One login → reconcile → batch attempt; never raises."""
        from .batch import BatchStopped, Binding
        reached = False
        self.port = None
        self.client = None
        try:
            from .protocol import LabyrinthClient
            from .acquisition import ProtocolAcquisitionPort
            from .captcha import HumanCaptcha
            from .owner_messages import captcha_message
            from .game_port import MaaGamePort
            from .app_version import read_installed_version
            self._progress(dict(stage='authenticating'))
            app_version=read_installed_version(self.controller,stopped=self.stop,server=server)
            self._checkpoint()
            if self.request.token_source == 'device':
                # Keep the master token in the runtime so a transient pre-action
                # failure can retry login safely with a fresh DeviceToken copy.
                source = self.device_token
                if source is None or not source.uid or not source.access_key:
                    raise BatchStopped('device_token_unreadable')
                from ..device_token import DeviceToken
                sdk_token = DeviceToken(source.uid, source.access_key, source.expires)
                self.client=LabyrinthClient('','',
                    cache_root=self.root,app_version=app_version,server=server,timings=self.timings,manual_captcha=HumanCaptcha(
                        lambda url,stage:self.emit(captcha_message(url,stage))),sdk_token=sdk_token)
            else:
                self.client=LabyrinthClient(self.request.username,self.request.password,
                    cache_root=self.root,app_version=app_version,server=server,timings=self.timings,manual_captcha=HumanCaptcha(
                        lambda url,stage:self.emit(captcha_message(url,stage))))
            self._checkpoint()
            binding=Binding(self.request.account_id,self.request.connection['serial'])
            self.port=ProtocolAcquisitionPort(self.client,None,binding,stopped=self.stop)
            self.port.timings=self.timings
            self.port.finish_timings=self._finish_timings
            self.port.game=MaaGamePort(self.tasker,self.port.stamp,server=server,stopped=self.stop,
                animation_setting=self.animation_setting_status)
            self.port.game.before_client_restart = lambda: self._before_client_restart(resource)
            self.port.game.on_client_started = lambda: self._bind_launched_client(resource)
            self.port.game.defer_client_start = (
                getattr(self.request, 'capture_backend', 'raw-gzip') == 'emulator-extras')
            self.client.before_game_login=self.port.game.prepare_protocol_login
            self._authenticate(binding)
            self._checkpoint()
            self._progress(dict(stage='recovering'))
            if self.request.reconcile_legacy:
                from .legacy_checkpoint import reconcile_idle
                reconcile_idle(server, self.port, self._legacy)
                return dict(outcome='legacy_idle_confirmed', batch_complete=False), True
            # Keep the validated ledger through handoff. A retry takes a fresh lock.
            with journal.locked():
                self._prepare_restart(journal)
                self._checkpoint()
                self._progress(dict(stage='ready'))
                reached = True
                return self._run_batch(binding,journal), True
        except BatchStopped as error:
            if self.timings.phase and error.args in (('runtime_ocr_preparation_failed',),('runtime_resources_timeout',)):
                player_log.text(f'文字识别初始化停止（阶段 {self.timings.phase[0]}）：{error.args[0]}。')
            return dict(outcome=str(error),batch_complete=False), reached
        except ImportError:
            if self.timings.phase:
                player_log.text(f'黎明界组件导入失败（阶段 {self.timings.phase[0]}）。')
            return dict(outcome='runtime_components_missing',batch_complete=False), reached
        except Exception as error:
            from .protocol import ProtocolFailure
            if isinstance(error, ProtocolFailure):
                return dict(outcome=str(error),batch_complete=False), reached
            kind=type(error).__name__
            if self.timings.phase and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',kind):
                player_log.text(f'黎明界组件异常（阶段 {self.timings.phase[0]}，异常类型 {kind}）。')
            return dict(outcome='adapter_failed',batch_complete=False), reached
        finally:
            try:
                if self.port is not None:self.port.close()
                elif self.client is not None:self.client.close()
            except Exception:
                pass

    def _protocol_retry_loop(self, server, journal, resource):
        """Retry transient pre-action failures inside this one Start.

        The attempt limit is cumulative for this Start, so alternating failure
        reasons share one budget. Every new Start gets a fresh budget.
        """
        from .restart import RestartTarget
        settings = self.request.settings
        attempts = 0
        self._retry_target = RestartTarget()
        try:
            while True:
                attempts += 1
                self.last_stage = None
                self._action_started = False
                result, reached = self._protocol_attempt(server, journal, resource)
                if self.stop() or not self._retryable(result, reached):
                    return result
                outcome = result.get('outcome')
                if attempts >= self._RETRY_LIMIT or attempts >= settings.max_attempts:
                    return result
                if not self._retry_ledger_reconcilable(journal):
                    return result
                player_log.text('开局前准备未完成（' + str(outcome)
                    + f'），{self._RETRY_WAIT_SECONDS:g} 秒后自动重试（第 {attempts} 次）。')
                self._progress(dict(stage='retrying'))
                if not self._wait_retry():
                    return result
        finally:
            self._retry_target = None

    def _prepare_restart(self, journal):
        from .restart import prepare_restart_locked
        prepare_restart_locked(self.request, self.port, journal, self.stop, self._progress,
            retry_target=self._retry_target)

    def _retry_ledger_reconcilable(self, journal):
        from .batch import Binding
        from .restart import retry_ledger_reconcilable
        binding = Binding(self.request.account_id, self.request.connection['serial'])
        return retry_ledger_reconcilable(journal, binding,
            reconcile_pending=not self.request.keep_old_run)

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
            JOCR(expected=[ocr_texts.text('common.pcr_mark')], roi=(0, 0, 192, 64), threshold=.8), sample)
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

        Check the local preference without changing ADB privileges. If it
        cannot be confirmed, the in-game menu is checked on the first map.
        MaaGamePort owns the subsequent client launch.
        """
        from .animation_setting import ERROR_HINT, ensure_animation_off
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
            self._log(ERROR_HINT)

    def _prepare_device_token(self, server):
        """Read the signed-in client's token (root) before connecting Maa.

        Unlike the optional animation probe this is a required step: every
        failure stops the run with a fixed reason code before a controller is
        connected, before login and before any game input.  There is no
        password fallback; the token stays in memory only.
        """
        from .batch import BatchStopped
        from ..device_token import ALL_REASONS, STOPPED, UNREADABLE, DeviceToken, read_device_token
        try:
            result = read_device_token(
                server.server_id, self.request.connection['adb_path'],
                self.request.connection['serial'], server.package, stopped=self.stop)
        except Exception:
            result = UNREADABLE
        self._checkpoint()
        if result == STOPPED:
            raise BatchStopped('stopped')
        if not isinstance(result, DeviceToken):
            raise BatchStopped(result if result in ALL_REASONS else UNREADABLE)
        self.device_token = result
        if server.server_id == 'cn-tencent':
            self._log('已从模拟器读取微信或 QQ 登录态并换取渠道登录令牌；本次任务只使用该令牌登录，不会使用已保存的账号密码，也不会把令牌保存到本机。')
        elif server.server_id == 'cn-oppo':
            self._log('已从模拟器读取 OPPO 账号 ticket 并换取渠道登录令牌；本次任务只使用该令牌登录，不会使用已保存的账号密码，也不会把令牌保存到本机。')
        else:
            self._log('已从模拟器读取登录令牌；本次任务只使用该令牌登录，不会使用已保存的账号密码，也不会把令牌保存到本机。')

    def run(self):
        stopped = self.stop()
        if stopped or self.request.access_mode != 'protocol':
            self.request.clear()
            return dict(outcome='stopped' if stopped else 'invalid_configuration', batch_complete=False)
        if self.request.settings.policy.mode == SMART_MODE:
            self._score_started_utc = datetime.now(timezone.utc)
            self._score_started_at = getattr(self.stop, 'now', time.monotonic)()
        self._progress(dict(stage='dependencies'))
        from .batch import BatchStopped
        from ..preset_execution import Journal
        from .timing import NativeTimings
        from .. import native, player_log
        from maa.tasker import Tasker
        self._progress(dict(stage='ledger'))
        area = self.root/'.runtime/labyrinth-work'
        from .servers import get_server
        server=get_server(self.request.server).server_id
        journal = Journal(area/'ledger' if server=='cn-bilibili' else area/'servers'/server/'ledger')
        # The server-specific record directory exists for every explicit start,
        # even when a fresh start has nothing to reconcile before authentication.
        journal.directory.mkdir(parents=True, exist_ok=True)
        # A second explicit owner cannot authenticate or use the controller
        # while this invocation is alive, even before the transaction lock.
        lease = Journal(area/'owner-lock')
        self.stop.on_stop(self._cancel)
        try:
            with lease.locked(), contextlib.ExitStack() as options:
                self._checkpoint()
                from .legacy_checkpoint import pending_checkpoint, store_directory
                serial = self.request.connection['serial']
                self._legacy = pending_checkpoint(store_directory(area, server, serial), server, serial,
                                                  self.request.account_id)
                if self._legacy and not self.request.reconcile_legacy:
                    raise BatchStopped('screen_pending_readback_unknown')
                if self.request.reconcile_legacy and not self._legacy:
                    raise BatchStopped('legacy_no_pending')
                if self.request.keep_old_run:
                    from .batch import Binding
                    from .restart import pending_intent
                    target = Binding(self.request.account_id, serial)
                    recovery = Journal(journal.directory/'restart')
                    with journal.locked(), recovery.locked():
                        pending_intent(journal, target, preflight=True)
                        retiring = pending_intent(recovery, target, preflight=True)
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
                if self.request.capture_backend == 'emulator-extras':
                    from .client_capture import prepare_direct_adb
                    prepare_direct_adb(self.request, self._checkpoint)
                if self.request.token_source == 'device':
                    self._progress(dict(stage='token_probe'))
                    self._prepare_device_token(get_server(server))
                if not self.request.reconcile_legacy:
                    self._progress(dict(stage='animation_probe'))
                    self._prepare_animation_setting(get_server(server))
                self._checkpoint()
                self._progress(dict(stage='local_cache'))
                native.RUNTIME=area/'runs'/self.run_id/'native'
                trace=native.RUNTIME/'maa/maafw.log'
                from .diagnostics import RuntimeDiagnostics
                try:
                    self.diagnostics=RuntimeDiagnostics(area/'runs'/self.run_id/'diagnostics')
                    self.timings.attach_diagnostics(self.diagnostics)
                    self.diagnostics.start()
                    self.stop.diagnostics=self.diagnostics
                except Exception:
                    self.diagnostics=None
                from ..database import DATABASE_SNAPSHOT, current_snapshot
                self.database_token=DATABASE_SNAPSHOT.set(current_snapshot())
                self.database_cancel=threading.Event()
                if self.request.settings.strategy.auto_database_update:
                    self._start_database_update()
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
                from .client_capture import initial_plan, connect
                plan = initial_plan(self.request, self._checkpoint)
                self.controller = connect(self.root, self.run_id, trace, connection, plan)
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
                if self.exclusive_process:
                    from ..frame_recognition import outer_frame_diagnostics
                    options.enter_context(outer_frame_diagnostics(self.tasker))
                self._enable_protocol_history_limit()
                result = self._protocol_retry_loop(server, journal, resource)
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
            from .protocol import ProtocolFailure
            if isinstance(error, ProtocolFailure):
                return dict(outcome=str(error),batch_complete=False)
            kind=type(error).__name__
            if self.timings.phase and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',kind):
                player_log.text(f'黎明界组件异常（阶段 {self.timings.phase[0]}，异常类型 {kind}）。')
            return dict(outcome='adapter_failed',batch_complete=False)
        finally:
            if self.database_cancel is not None:self.database_cancel.set()
            try:self.timings.transition(None)
            except Exception:self.timing_collection = 'incomplete'
            if self.tasker is not None:
                metrics = None
                if not self.ocr_success:
                    try:
                        if self.native_timings and not self.native_timings.trace_collected:
                            self._finish_timings()
                        metrics = self.timings.payload()
                        if self.native_timings:
                            metrics['ocr'] = dict(count=self.native_timings.ocr_count, total_ms=self.native_timings.ocr_ms)
                    except Exception:
                        self.timing_collection = 'incomplete'
                player_log.capture(self.tasker, 'complete' if self.ocr_success else 'stopped', timings=metrics)
            if self.device_token is not None:
                self.device_token.clear()
                self.device_token=None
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
                try:
                    if not self.native_timings.save_performance_summary(self.request.access_mode):
                        self.timing_collection = 'incomplete'
                except Exception:
                    self.timing_collection = 'incomplete'
                try:self.native_timings.close()
                except Exception:self.timing_collection = 'incomplete'
            if self._startup_controller is not None:
                if self.controller is not None:
                    self.controller.close()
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
                    if self.database_thread is not None:self.database_thread.join(timeout=1)
                finally:
                    if self.database_token is not None:
                        from ..database import DATABASE_SNAPSHOT
                        DATABASE_SNAPSHOT.reset(self.database_token)
                        self.database_token=None


def run_owned(request, stream, emit, *, runtime_factory=OwnedRuntime, exclusive_process=False):
    strategy=getattr(getattr(request,'settings',None),'strategy',None)
    stop=StopSignal(stream,emit,response_interval_ms=getattr(strategy,'response_interval_ms',300))
    runtime=runtime_factory(request,stop,emit)
    if exclusive_process:
        runtime.exclusive_process = True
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
