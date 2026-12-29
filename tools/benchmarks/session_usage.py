"""Convert cumulative Claude CLI session counters into per-turn deltas."""


def account_turn(data, previous):
    """Update previous in log order. Tokens in usage are already per invocation."""
    session = data.get('session_id')
    prior = previous.get(session, {}) if session else {}
    totals = {key: data[key] for key in ('total_cost_usd', 'duration_api_ms') if data.get(key) is not None}
    if session:
        previous[session] = {**prior, **totals}
    return {key: value - prior.get(key, 0) if value >= prior.get(key, 0) else value
            for key, value in totals.items()}
