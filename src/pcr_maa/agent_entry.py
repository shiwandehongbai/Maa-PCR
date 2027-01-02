"""Fixed Alpha action. Authority comes only from a trusted, per-invocation owner.

Importing this module never starts work or selects AgentServer SDK mode. The
standalone launcher has no execution-context provider and therefore fails closed.
"""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import threading
import time
from uuid import uuid4

from maa.custom_action import CustomAction
from . import gui_contract, ocr_texts, supported_daily
from .daily import load_config

ACTION = 'PCRAlphaExecuteSupported'
ENTRY = 'PCRAlphaEntry'
ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / '.runtime/daily-config.json'
LOG_ROOT = ROOT / '.runtime/alpha-agent'
SELECTION_LIMIT = 4096
# A self-contained axis request carries five units and up to 90 rows, so it is
# larger than a module selection. It gets its own bound; the daily bound stands.
AXIS_SELECTION_LIMIT = 64 * 1024


def _axis_early_end_clean(report):
    """True when the battle itself ended before the axis and the runner still
    read the result and returned to the list (no manual handling needed)."""
    steps = report.get('steps')
    if type(steps) is not list or len(steps) != 1 or type(steps[0]) is not dict:
        return False
    result = steps[0].get('result')
    if type(result) is not dict:
        return False
    early = result.get('early_end')
    cleanup = result.get('cleanup')
    return (type(early) is dict and bool(early.get('reason'))
            and result.get('error') is None
            and type(cleanup) is dict and cleanup.get('attempted') is True)


def _axis_request(value):
    """Detection only: the request stays data, never authority for this entry."""
    if type(value) is not dict:
        return False
    from . import axis_contract
    return value.get('kind') == axis_contract.KIND


_SELECTION_NODES = {
    'schedule_onekey': 'Schedule', 'event': 'Event', 'abyss': 'Abyss', 'deep': 'Deep',
    'rewards': 'Rewards', 'very_hard': 'VeryHard', 'hard': 'Hard', 'normal': 'Normal',
    'guide_trial': 'GuideTrial', 'clan_battle_simulation': 'ClanBattleSimulation',
    'clan_battle_daily': 'ClanBattleDaily', 'sanctum_survey': 'SanctumSurvey',
    'temple_survey': 'TempleSurvey', 'tower_cloister': 'TowerCloister', 'rewards_final': 'RewardsFinal',
}
_OPTIONAL_SELECTIONS = {'guide_trial', 'clan_battle_simulation', 'clan_battle_daily',
                        'sanctum_survey', 'temple_survey', 'tower_cloister'}


def parse_selection(raw, *, context=None):
    """Read fixed PI data nodes in this invocation; return only canonical data."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate_selection_field')
            result[key] = value
        return result

    def invalid(value):
        raise ValueError('non_finite_selection_value')

    if type(raw) is not str or len(raw) > AXIS_SELECTION_LIMIT:
        raise ValueError('invalid_selection_json')
    oversized = len(raw) > SELECTION_LIMIT
    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    except ValueError:
        if oversized:
            raise ValueError('invalid_selection_json') from None
        raise
    if _axis_request(value):
        from . import axis_contract
        return axis_contract.validate_request(value)
    if oversized:
        raise ValueError('invalid_selection_json')
    if type(value) is dict and 'selection_mode' in value:
        if (value.get('selection_mode') != 'pi_nodes_v1' or context is None
                or set(value) not in ({'selection_mode'}, {'selection_mode', 'selected_modules'})):
            raise ValueError('invalid_pi_selection_mode')
        # Fixed PI data slots, never a caller-supplied registry or node path.
        flags = {}
        for module, suffix in _SELECTION_NODES.items():
            node = context.get_node_data('PCRAlphaSelect' + suffix)
            if node is None and (module in _OPTIONAL_SELECTIONS or module == 'abyss'):
                flags[module] = False  # Older bundles do not contain the new opt-in slot.
                continue
            if (type(node) is not dict or node.get('enabled') is not False
                    or node.get('action') != {'type': 'DoNothing', 'param': {}}
                    or node.get('next') != [] or node.get('on_error') != []):
                raise ValueError('invalid_pi_selection_node')
            data = node.get('attach')
            if (type(data) is not dict or set(data) != {'selected'}
                    or type(data['selected']) is not bool):
                raise ValueError('invalid_pi_selection_data')
            flags[module] = data['selected']
        selected = [name for name in supported_daily.MODULE_ORDER if flags[name]]
        if 'selected_modules' in value:
            if type(value['selected_modules']) is not list:
                raise ValueError('invalid_pi_selection_order')
            ordered = gui_contract.make_combination(value['selected_modules'], rewards_final=flags['rewards_final'])
            if set(ordered['selected_modules']) != set(selected):
                raise ValueError('pi_selection_order_mismatch')
            selected = ordered['selected_modules']
        value = dict(version=1, selected_modules=selected, rewards_final=flags['rewards_final'])
    if type(value) is dict and 'module_flags' in value:
        flags = value['module_flags']
        required = set(supported_daily.MODULE_ORDER) - _OPTIONAL_SELECTIONS
        if (set(value) != {'version', 'module_flags', 'rewards_final'}
                or type(flags) is not dict
                or set(flags) - _OPTIONAL_SELECTIONS not in (required, required - {'abyss'}, required - {'abyss', 'normal'})
                or any(type(enabled) is not bool for enabled in flags.values())):
            raise ValueError('invalid_module_flags')
        value = dict(version=value['version'],
                     selected_modules=[name for name in supported_daily.MODULE_ORDER if flags.get(name, False)],
                     rewards_final=value['rewards_final'])
    return gui_contract.validate_combination(value)


@dataclass(frozen=True)
class ExecutionContext:
    """Owner integration dependency, NOT a PI/JSON/environment permission schema.

    A trusted provider must atomically consume fresh authorization, verify the
    owner's actual controller/display binding and bind it to this root and exact
    selection. Stored local_config or PI_CONTROLLER alone cannot establish this.
    The current launcher supplies no provider. Never populate this from task
    parameters, saved instances, old audit images or unverified display values.
    """
    invocation_id: str
    root_task_id: int
    controller_uuid: str
    serial: str
    combination: dict
    execute: bool
    game_day: str
    count_context: str
    deadline: float
    input_display: int | None = None
    screenshot_display: str | None = None
    schedule_authorizations: tuple = ()
    schedule_attest_current_plan: bool = False
    schedule_confirm_new_cycle: bool = False
    mumu: dict | None = None
    controller: dict | None = None
    observation_source: object = None  # Trusted live callable, never saved/PI data.
    clan_consumption_consent: object = None
    owner_core_sha256: str | None = None
    timing_owner_pid: int | None = None
    timing_owner_log: str | None = None


class AlphaEntry(CustomAction):
    def __init__(self, registry, *, execution_context=None):
        super().__init__()
        self.registry = registry
        self.execution_context = execution_context
        self._lock = threading.Lock()
        self._roots = set()
        self._invocations = set()
        self.last_result = None

    def _authorize(self, context, task_id, selection):
        if self.execution_context is None:
            raise ValueError('trusted_owner_execution_context_required')
        axis = _axis_request(selection)
        # A Python dependency installed by trusted owner code, never task JSON.
        grant = self.execution_context(context, selection if axis
                                       else gui_contract.validate_combination(selection))
        if type(grant) is not ExecutionContext:
            raise ValueError('invalid_owner_execution_context')
        if (type(grant.invocation_id) is not str
                or not re.fullmatch(r'[0-9a-f]{32}', grant.invocation_id)
                or grant.invocation_id in self._invocations):
            raise ValueError('invalid_or_consumed_owner_invocation')
        self._invocations.add(grant.invocation_id)  # consume even on later failure
        if (type(grant.root_task_id) is not int or grant.root_task_id != task_id
                or grant.execute is not True):
            raise ValueError('owner_authority_does_not_match_invocation')
        if axis:
            # The owner echoes the canonical request; no daily combination check.
            if grant.combination != selection:
                raise ValueError('owner_authority_does_not_match_invocation')
        elif gui_contract.validate_combination(grant.combination) != selection:
            raise ValueError('owner_authority_does_not_match_invocation')
        if (type(grant.deadline) not in (int, float) or not math.isfinite(grant.deadline)
                or grant.deadline <= time.monotonic()):
            raise ValueError('finite_future_monotonic_deadline_required')
        if (type(grant.controller_uuid) is not str or not grant.controller_uuid
                or type(grant.serial) is not str or not grant.serial
                or type(grant.schedule_authorizations) is not tuple
                or any(type(n) is not str for n in grant.schedule_authorizations)
                or type(grant.schedule_attest_current_plan) is not bool
                or type(grant.schedule_confirm_new_cycle) is not bool):
            raise ValueError('invalid_owner_binding_or_permissions')
        if not axis and selection['selected_modules'] == ['clan_battle_daily']:
            if (not callable(grant.clan_consumption_consent) or type(grant.owner_core_sha256) is not str
                    or re.fullmatch('[0-9a-f]{64}', grant.owner_core_sha256) is None):
                raise ValueError('trusted_clan_consumption_consent_required')
        elif not axis and grant.clan_consumption_consent is not None:
            raise ValueError('unexpected_clan_consumption_consent')
        owner = context.tasker
        if not owner.inited or owner.stopping:
            raise RuntimeError('owner_stopped_or_uninitialized_outcome_unknown')
        # Read only the already-bound controller; no discovery/connection/input.
        if owner.controller.uuid != grant.controller_uuid:
            raise ValueError('owner_controller_binding_mismatch')
        config = load_config(CONFIG_PATH)
        from .device import SERIAL
        if config['version'] == 4:
            from .daily import validate_controller
            try:
                validate_controller(grant.controller)
            except ValueError as exc:
                raise ValueError('invalid_owner_binding_or_permissions') from exc
            binding_matches = (type(grant.controller) is dict
                and grant.controller == config['controller'] and grant.mumu is None
                and grant.input_display is None and grant.screenshot_display is None)
        elif config['version'] == 3:
            from .daily import validate_mumu
            try:
                validate_mumu(grant.mumu)
            except ValueError as exc:
                raise ValueError('invalid_owner_binding_or_permissions') from exc
            binding_matches = (grant.controller is None and type(grant.mumu) is dict and grant.mumu == config['mumu']
                               and grant.input_display is None and grant.screenshot_display is None)
        else:
            binding_matches = (grant.controller is None and grant.mumu is None and type(grant.input_display) is int
                and type(grant.screenshot_display) is str and grant.screenshot_display.isdecimal()
                and config['device'] == dict(input_display=grant.input_display,
                                             screenshot_display=grant.screenshot_display))
        if (not binding_matches or config.get('connection', {}).get('serial', SERIAL) != grant.serial):
            raise ValueError('local_config_owner_binding_mismatch')
        if not axis:
            supported_daily.validate(config, execute=grant.execute, game_day=grant.game_day,
                context=grant.count_context, schedule_authorizations=grant.schedule_authorizations,
                schedule_attest_current_plan=grant.schedule_attest_current_plan,
                selected_modules=selection['selected_modules'], rewards_final=selection['rewards_final'])
        return grant, config

    def _publish(self, result):
        self.last_result = result
        if result['report_path'] and not Path(result['report_path']).is_file():
            result['report_path'] = None
        LOG_ROOT.mkdir(parents=True, exist_ok=True)
        receipt = LOG_ROOT / ('entry-' + uuid4().hex + '.json')
        result['entry_receipt'] = str(receipt)
        with receipt.open('x', encoding='utf-8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        # MFA AgentHelper handles the existing "info:" protocol in its run log.
        from . import player_log
        import sys
        player_log.flush()
        player_log.write_protocol(sys.stdout, 'info: PCR Alpha ' + json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n')

    def _write_manifest(self):
        """Diagnostic only: refresh node evidence for the owner's failure rows."""
        try:
            from .ocr_diagnostics import write_evidence_manifest
            write_evidence_manifest(owner='daily')
        except Exception:
            pass

    def run(self, context, argv):
        """SDK boundary: explicit failure for every exception, no retry or wait."""
        acquired = False
        report = None
        axis = False
        session_token = None
        result = dict(outcome='unknown', action_success=False, daily_complete=False,
                      supported_chain_complete=False, report_path=None)
        try:
            acquired = self._lock.acquire(blocking=False)
            if not acquired:
                raise RuntimeError('concurrent_alpha_entry_rejected')
            if argv.custom_action_name != ACTION:
                raise ValueError('unexpected_alpha_action')
            task_id = context.get_task_job().job_id
            if (type(task_id) is not int or task_id <= 0 or argv.task_detail.task_id != task_id
                    or task_id in self._roots):
                raise ValueError('invalid_or_repeated_root_no_retry')
            self._roots.add(task_id)
            selection = parse_selection(argv.custom_action_param, context=context)
            axis = _axis_request(selection)
            result['combination'] = selection
            if not axis and not gui_contract.build_plan(selection):
                raise ValueError('empty_selection')
            grant, config = self._authorize(context, task_id, selection)
            from . import native as _native_ocr
            package = None
            if type(config.get('controller')) is dict:
                package = config['controller'].get('app_package')
            elif type(config.get('mumu')) is dict:
                package = config['mumu'].get('app_package')
            try:
                channel = ocr_texts.channel_for_package(package) if type(package) is str else None
            except ocr_texts.OcrTextError:
                channel = None
            session_token = ocr_texts.begin_session(channel=channel)
            ocr_texts.clear_evidence()
            ocr_texts.install_context_overrides(context, _native_ocr.RESOURCE)
            self._write_manifest()
            if axis:
                from . import axis_runner
                directory = axis_runner.RUN_ROOT / ('run-' + uuid4().hex)
            else:
                directory = supported_daily.CONTROL_ROOT / ('run-' + uuid4().hex)
            result['report_path'] = str(directory / 'report.json')
            from . import native
            token = native.RUN_DEADLINE.set(min(grant.deadline, native.RUN_DEADLINE.get()))
            try:
                with self.registry.scope(context, deadline=native.RUN_DEADLINE.get(),
                                         owner_source=grant.observation_source) as facade:
                    try:
                        if axis:
                            from . import axis_runner
                            report = axis_runner.run_owned(facade, selection, directory)
                        elif selection['selected_modules'] == ['clan_battle_simulation']:
                            from .clan_battle import run_owned
                            report = run_owned(facade, config, directory)
                        elif selection['selected_modules'] == ['clan_battle_daily']:
                            from .clan_battle_batch import run_owned
                            report = run_owned(facade, config, directory,
                                consumption_consent=grant.clan_consumption_consent, owner_core_sha256=grant.owner_core_sha256)
                        else:
                            if (type(getattr(grant, 'timing_owner_pid', None)) is int
                                    and isinstance(getattr(grant, 'timing_owner_log', None), str)):
                                facade.timing_owner = grant
                            report = supported_daily.execute_supported(facade, config,
                                execute=grant.execute, game_day=grant.game_day, context=grant.count_context,
                                directory=directory, source='Alpha Agent owner-bound invocation',
                                schedule_authorizations=grant.schedule_authorizations,
                                schedule_attest_current_plan=grant.schedule_attest_current_plan,
                                **(dict(schedule_confirm_new_cycle=True) if grant.schedule_confirm_new_cycle else {}),
                                selected_modules=selection['selected_modules'], rewards_final=selection['rewards_final'])
                    finally:
                        from . import player_log
                        player_log.capture(facade, report.get('outcome', 'unknown') if isinstance(report, dict) else 'unknown')
                # Scope exit must succeed before interpreting a business report.
            finally:
                native.RUN_DEADLINE.reset(token)
            ok = (report.get('outcome') == 'complete'
                  and (report.get('supported_chain_complete') is True
                       or _axis_early_end_clean(report))
                  and (axis or report.get('daily_complete') is False))
            result.update(outcome=report.get('outcome', 'unknown'), action_success=ok,
                          supported_chain_complete=ok, summary=gui_contract.result_text(report))
        except BaseException as exc:
            result.update(outcome='unknown', action_success=False, supported_chain_complete=False,
                          error=str(exc) or type(exc).__name__, exception_type=type(exc).__name__)
            result['summary'] = gui_contract.result_text(result)
            # A returned failed report remains useful when scope exit fails.
            # Preserve only its display text; the SDK result above stays unknown.
            try:
                failed_states = ('stopped', 'failed', 'interrupted')
                if (type(report) is dict and report.get('outcome') in failed_states
                        and report.get('supported_chain_complete') is False
                        and (axis or report.get('daily_complete') is False)
                        and type(report.get('steps')) is list
                        and any(type(step) is dict and step.get('status') in failed_states
                                for step in report['steps'])):
                    failed_summary = gui_contract.result_text(report)
                    if isinstance(failed_summary, str) and failed_summary.strip():
                        result['summary'] = failed_summary + '\n执行边界异常：' + result['error']
            except BaseException:
                # Malformed display data must not replace the original failure.
                pass
        finally:
            self._write_manifest()
            try:
                self._publish(result)
            except BaseException:
                if result.get('error'):
                    result['source_error'] = result['error']
                result.update(outcome='unknown', action_success=False, supported_chain_complete=False,
                              error='alpha_result_publication_failed')
                result['summary'] = gui_contract.result_text(result)
                self.last_result = result
            if acquired:
                self._lock.release()
            if session_token is not None:
                ocr_texts.end_session(session_token)
        return result['action_success'] is True


def install_action(server, *, execution_context=None):
    from .agent_callbacks import AgentCallbacks
    registry = AgentCallbacks()
    registry.install()
    action = AlphaEntry(registry, execution_context=execution_context)
    if not server.register_custom_action(ACTION, action):
        raise RuntimeError('cannot_register_alpha_entry')
    return action


def main(argv=None, *, execution_context=None):
    """Official server lifecycle; owner integration can supply a trusted provider."""
    server = None
    started = False
    code = 1
    try:
        # MUST precede SDK initialization, including log configuration.
        from maa.agent.agent_server import AgentServer
        server = AgentServer
        import sys
        args = sys.argv[1:] if argv is None else argv
        if len(args) != 1 or not isinstance(args[0], str) or not args[0].strip():
            raise ValueError('expected_one_agent_identifier')
        from maa.tasker import Tasker
        from maa.define import LoggingLevelEnum
        Tasker.set_log_dir(LOG_ROOT / ('server-' + uuid4().hex))
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        # Keep the native callback alive through server shutdown.
        _action = install_action(server, execution_context=execution_context)
        if not server.start_up(args[0]):
            raise RuntimeError('alpha_agent_startup_failed')
        started = True
        server.join()  # main thread only; never inside a business callback
        code = 0
    except BaseException as exc:
        try:
            print('error: PCR Alpha server failed: ' + type(exc).__name__, flush=True)
        except BaseException:
            pass
    finally:
        if started:
            try:
                server.shut_down()
            except BaseException:
                code = 1
    return code
