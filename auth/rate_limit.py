import time
from collections import defaultdict, deque

_STORE = defaultdict(lambda: deque())

def check_rate_limit(key: str, penalty: int = 10):
    now = time.time()
    q = _STORE[key]
    if q and (now - q[-1]) < penalty:
        retry_after = int(penalty - (now - q[-1])) + 1
        return False, retry_after
    q.append(now)
    if len(q) > 200:
        q.popleft()
    return True, 0
