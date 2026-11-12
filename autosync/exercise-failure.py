"""One-shot development-only outage exercise. Never sends a production request."""
import sync

def offline(payload):
    raise ValueError('SIMULATED_OPERATOR_UNAVAILABLE; no production request made')

result=sync.run_attempt(sync.bundle,offline,sync.HERE/'status.json',force=True)
print(result['status'])
raise SystemExit(1 if result['status']=='PENDING_RETRY' else 0)
