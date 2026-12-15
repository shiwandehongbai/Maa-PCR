"""Create or check a synthetic legacy attempts profile and a READY batch."""
import json
from pathlib import Path
import sys


def exercise(player, *, create=False):
    sys.path.insert(0, str(player / 'src'))
    from pcr_maa.labyrinth.batch import Binding
    from pcr_maa.labyrinth.config import Settings
    from pcr_maa.labyrinth.records import RunRecord

    profile = player / 'pcr-alpha-v1/config/instances/pcr-labyrinth-v1.json'
    journal = player / '.runtime/labyrinth-work/ledger'
    run_id = 'a' * 32
    ledger = journal / 'runs' / run_id / 'events.jsonl'
    checkpoint = journal / 'batch-checkpoint.json'
    binding = Binding(999000001, 'isolated-fixture')
    if create:
        settings = Settings.parse(dict(version=1, goals=[dict(guild_id=1, clears=3, mode='attempts')]))
        profile.parent.mkdir(parents=True, exist_ok=True)
        draft = dict(guild_id=1, enabled=True, clears='3', mode='attempts')
        config = dict(settings.payload(), draft_goals=[draft])
        with profile.open('x', encoding='utf-8') as stream:
            json.dump(dict(PcrLabyrinthSettingsV1=json.dumps(config)), stream)
        record = RunRecord(journal, run_id, binding)
        record.append('started', settings=settings.payload())
        record.append('failed', enter_id=101, guild_id=1, difficulty=1, frame=1,
                      outcome='failed_max_retry', completed={1: 1}, failed={1: 1})
        record.append('cleared', enter_id=102, guild_id=1, difficulty=1, frame=2, completed={1: 2})
        record.checkpoint(settings.payload(), 'ready', {1: 2}, {1: 1})

    config = json.loads(json.loads(profile.read_bytes())['PcrLabyrinthSettingsV1'])
    assert config.pop('draft_goals') == [dict(guild_id=1, enabled=True, clears='3', mode='attempts')]
    settings = Settings.parse(config)
    assert len(settings.goals) == 1
    goal = settings.goals[0]
    assert (goal.guild_id, goal.clears, goal.mode) == (1, 3, 'attempts')
    recovered = RunRecord.recover(journal, binding, settings.payload())
    assert recovered['run_id'] == run_id and recovered['stage'] == 'ready'
    assert recovered['completed'] == {'1': 2} and recovered['failed'] == {'1': 1}
    return (profile, ledger, checkpoint)


if __name__ == '__main__':
    installed, *options = sys.argv[1:]
    assert options in ([], ['--create'])
    player = Path(installed).resolve()
    files = exercise(player, create=bool(options))
    if options:
        print(json.dumps([path.relative_to(player).as_posix() for path in files]))
    else:
        print(json.dumps(dict(mode='attempts', target=3, completed=2, failed=1, ready_restored=True)))
