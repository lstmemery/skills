"""Explicit temporary Go capacity; never an ordinary or availability fallback."""

from .records import JobError, digest, encoded, fields, integer, invalid, text, validate_effort


def validate_config(config):
    fields(config, ['enabled', 'temporary', 'levels'], label='pi_lane')
    if type(config['enabled']) is not bool or config['temporary'] is not True:
        invalid('pi_lane requires boolean enabled and temporary=true')
    levels = config['levels']
    if not isinstance(levels, dict) or set(levels) != {str(i) for i in range(1, 7)}:
        invalid('pi_lane must contain exactly levels 1–6')
    for route in levels.values():
        fields(route, ['model', 'effort', 'status'], label='pi_lane level')
        text(route['model'], 'Pi Go model', 200)
        validate_effort('pi', route['effort'])
        if route['status'] not in ('matched', 'approximate', 'trial'):
            invalid('pi_lane status must be matched, approximate, or trial')
    return config


def select(config, level):
    if config is None or config['enabled'] is not True:
        raise JobError('unavailable_capability', 'temporary pi_lane is disabled or not configured')
    integer(level, 'pi_lane model_level', 1, 6)
    route = config['levels'][str(level)]
    return {'lane': 'pi_go', 'lane_sha256': digest(encoded(config)),
            'level': level, 'choice': 'explicit_opt_in', 'runtime': 'pi',
            'provider': 'opencode-go', 'model': route['model'], 'effort': route['effort'],
            'status': route['status'], 'fallback': None,
            'requested': {'model': route['model'], 'effort': route['effort'],
                          'harness': 'pi', 'provider': 'opencode-go'}}
