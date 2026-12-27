"""单次编辑器试跑。只有当前确认请求能放行一次资源动作。"""

from collections import deque
from collections.abc import Callable
from threading import Condition
from time import monotonic
from uuid import uuid4

HEARTBEAT_TIMEOUT = 1.5
POLL_MS = 50
ACTION_NAMES = {
    'card_reader': '刷卡（可能消耗门禁卡）',
    'door': '开门',
    'electronic_safe': '开启电子保险箱',
    'mechanical_safe': '开启机械保险箱',
    'box': '开启容器',
}


class TrialSession:
    def __init__(self, publish: Callable, ref: dict) -> None:
        self.run_id = uuid4().hex
        self.ref = ref
        self._condition = Condition()
        self._publish = publish
        self._phase = 'running'
        self._deadline = monotonic() + HEARTBEAT_TIMEOUT
        self._pending = None
        self._logs = deque(maxlen=100)
        self._seq = 0
        self._progress = None
        self.log('正在准备试跑')

    def snapshot(self) -> dict:
        with self._condition:
            return {
                'run_id': self.run_id,
                'ref': self.ref,
                'phase': self._phase,
                'progress': self._progress,
                'pending': self._pending,
                'logs': list(self._logs),
            }

    def progress(self, cursor: int, total: int) -> None:
        with self._condition:
            update = {'index': cursor, 'total': total}
            if total and update != self._progress and self._phase == 'running':
                self._progress = update
                self.log(f'试跑进度 {min(cursor + 1, total)}/{total}')

    def log(self, message: str) -> None:
        with self._condition:
            self._seq += 1
            row = {'seq': self._seq, 'message': message, 'phase': self._phase}
            self._logs.append(row)
            self._publish('trial_log', {'run_id': self.run_id, **row})
            self._publish('trial_status', self.snapshot())

    def can_input(self) -> bool:
        with self._condition:
            return self._phase == 'running' and not self.expired()

    def expired(self, *, margin: float = 0) -> bool:
        with self._condition:
            return (
                self._phase in ('running', 'waiting') and monotonic() + margin >= self._deadline
            )

    def _check(self, run_id: str) -> None:
        if (
            self.run_id != run_id
            or self._phase not in ('running', 'waiting')
            or self.expired()
        ):
            raise ValueError('本次试跑已失效')

    def heartbeat(self, run_id: str) -> None:
        with self._condition:
            self._check(run_id)
            self._deadline = monotonic() + HEARTBEAT_TIMEOUT

    def finish(self, phase: str, message: str) -> None:
        with self._condition:
            if self._phase not in ('running', 'waiting'):
                return
            self._phase = phase
            self._pending = None
            self._condition.notify_all()
            self.log(message)

    def confirm(self, run_id: str, request_id: str, confirmed: bool) -> None:
        with self._condition:
            self._check(run_id)
            if (
                type(confirmed) is not bool
                or not self._pending
                or request_id != self._pending['request_id']
            ):
                raise ValueError('确认请求无效或已处理')
            if not confirmed:
                self.finish('cancelled', '已取消本次试跑')
                return
            self._pending = None
            self._phase = 'running'
            self._condition.notify_all()
            self.log('已确认本次操作')

    def request(self, kind: str, stopped: Callable[[], bool]) -> bool:
        with self._condition:
            if self._phase != 'running' or stopped() or self.expired():
                return False
            message = f'是否允许本次{ACTION_NAMES[kind]}？'
            self._phase = 'waiting'
            self._pending = {
                'request_id': uuid4().hex,
                'kind': kind,
                'message': message,
            }
            self.log(message)
            while self._pending and not stopped() and not self.expired():
                self._condition.wait(timeout=POLL_MS / 1000)
            return self._phase == 'running' and not stopped() and not self.expired()
