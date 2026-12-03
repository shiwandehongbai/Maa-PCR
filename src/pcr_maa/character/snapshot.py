"""Overlay the run's verified unit facts onto catalog profiles.

A run pins one CN master (``common_cn.DATABASE_SNAPSHOT``).  Verification
replaces estimates with facts and leaves opinions alone: attack type and battle
position come from the master, while every damage, support and player score
stays whatever the catalog carries.
"""
import copy

def apply_unit_facts(profiles, facts, version, *, profile_factory):
    """Overlay verified position and attack type on catalog profiles.

    ``profile_factory`` builds a profile from raw data; the scoring layer passes
    its own so this module never has to import it.
    """
    result = {}
    for key, profile in profiles.items():
        data = copy.deepcopy(profile.data)
        fact = facts.get(key)
        if fact:
            data.update(fact)
            confidence = data.setdefault('dataConfidence', {})
            for field in fact:
                confidence[field] = 'master-cn-' + version
            data['databaseVersion'] = version
        result[key] = profile_factory(data)
    return result
