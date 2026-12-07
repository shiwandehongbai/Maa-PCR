"""Owned axis runner: validate the request, run the training-ground startup flow, report.

The request is rebuilt into the saved-document shape and its confirmation is
recomputed before any device input. The runner never reads the player's
document, never retries a failed input and never invents an axis step.

The axis runner owns its run root (``.runtime/axis-work``) and its report shape:
``kind``/``run_id`` identify the run, ``steps`` stay the shared business-report
skeleton, and no daily module keeps or projects this report.
"""
from pathlib import Path

from . import player_log
from .axis_calibration import load_calibration
from .axis_contract import DELAY_UNIT_ID, START_PAGE_FORMATION, validate_request
from .control_io import atomic_json

ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = ROOT / '.runtime/axis-work'
OPERATION = 'axis_runner'


def request_summary(request):
    units = [dict(unit_id=row['unit_id'], name=row['name']) for row in request['units']]
    return dict(version=request['version'], kind=request['kind'], units=units, stars=list(request['stars']),
        battle_speed=request['battle_speed'], auto=request['auto'],
        set_by_unit=dict(request['set_by_unit']), axis_steps=len(request['axis']),
        delay_steps=sum(1 for step in request['axis'] if step['unit_id'] == DELAY_UNIT_ID),
        confirmed_for=request['confirmed_for'], adapter=request['adapter'],
        end_mode=request['end_mode'], start_page=request['start_page'],
        start_scene=request['start_scene'])


def run_owned(tasker, request, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    request = validate_request(request)
    summary = request_summary(request)
    try:
        calibration = load_calibration()
    except (ValueError, RuntimeError, OSError) as exc:
        result = dict(outcome='stopped', supported_chain_complete=False,
            error=str(exc) or type(exc).__name__, battle_start='not_sent')
    else:
        from .axis_runner_native import NativeAxisRunner
        if request['battle_speed'] not in (1, 2):
            player_log.text('打轴器：战斗内执行只支持 1 倍速或 2 倍速，本次未开始。')
        elif request['start_page'] == START_PAGE_FORMATION:
            player_log.text('打轴器：正在核对队伍编组页。')
        else:
            player_log.text('打轴器：正在核对魔物详情页。')
        runner = NativeAxisRunner(tasker, directory / 'native', request, calibration)
        result = runner.run_startup()
        if result.get('outcome') != 'complete' and result.get('cleanup') is not None:
            player_log.text('打轴器：本次已停止，已尝试退出战斗并返回列表。')
    early_clean = (type(result.get('early_end')) is dict
                   and bool(result['early_end'].get('reason'))
                   and isinstance(result.get('cleanup'), dict)
                   and result['cleanup'].get('attempted') is True)
    complete = (result.get('outcome') == 'complete' and not result.get('error')
                and (result.get('supported_chain_complete') is True or early_clean))
    report = dict(kind=OPERATION, run_id=directory.name,
        outcome='complete' if complete else 'stopped',
        supported_chain_complete=complete and result.get('supported_chain_complete') is True,
        steps=[dict(name=OPERATION, status='complete' if complete else 'stopped', result=result)],
        request=summary)
    atomic_json(directory / 'report.json', report)
    return report
