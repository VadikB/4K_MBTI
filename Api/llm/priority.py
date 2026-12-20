"""Общая ограниченная мощность LLM: ожидающие 1 → 2 → 3, без прерывания запросов."""
from contextlib import contextmanager
from contextvars import ContextVar
from enum import IntEnum
import itertools
import threading
import time


class Priority(IntEnum):
    REPLY = 1
    PREPARATION = 2
    ANALYSIS = 3


_current = ContextVar('llm_priority', default=Priority.ANALYSIS)


@contextmanager
def using_priority(priority):
    token = _current.set(Priority(priority))
    try:
        yield
    finally:
        _current.reset(token)


class PrioritySlots:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError('LLM_CAPACITY_INVALID')
        self.capacity = capacity
        self._value = capacity
        self._condition = threading.Condition()
        self._sequence = itertools.count()
        self._waiting = []
        self._external = {}

    def acquire(self, blocking=True, timeout=None):
        if not blocking and timeout is not None:
            raise ValueError('timeout is incompatible with non-blocking acquire')
        end = None if timeout is None else time.monotonic() + timeout
        ticket = (int(_current.get()), next(self._sequence))
        with self._condition:
            self._waiting.append(ticket)
            try:
                while True:
                    if self._value and ticket == min(self._waiting):
                        self._value -= 1
                        return True
                    remaining = None if end is None else end - time.monotonic()
                    if not blocking or (remaining is not None and remaining <= 0):
                        return False
                    self._condition.wait(remaining)
            finally:
                self._waiting.remove(ticket)
                self._condition.notify_all()

    def register(self, key, priority):
        """Ожидающая durable работа участвует в общем выборе без отдельного потока."""
        with self._condition:
            if key not in self._external:
                ticket=(int(Priority(priority)),next(self._sequence))
                self._external[key]=ticket
                self._waiting.append(ticket)
            self._condition.notify_all()

    def unregister(self, key):
        with self._condition:
            ticket=self._external.pop(key,None)
            if ticket is not None:self._waiting.remove(ticket)
            self._condition.notify_all()

    def take(self, key):
        with self._condition:
            ticket=self._external.get(key)
            if ticket is None or not self._value or ticket!=min(self._waiting):return False
            self._value-=1
            self._waiting.remove(ticket)
            del self._external[key]
            return True

    def has_capacity(self):
        with self._condition:
            return self._value > 0

    def release(self):
        with self._condition:
            if self._value == self.capacity:
                raise ValueError('LLM slot released too many times')
            self._value += 1
            self._condition.notify_all()


_pools = {}
_lock = threading.Lock()


def shared_slots(capacity):
    with _lock:
        return _pools.setdefault(capacity, PrioritySlots(capacity))


_reserved = ContextVar('reserved_llm_slots', default=None)


@contextmanager
def reserved_slot(slots):
    """Диспетчер уже владеет мощностью; транспорт не захватывает её второй раз."""
    token = _reserved.set(slots)
    try:
        yield
    finally:
        _reserved.reset(token)


def owns_slot(slots):
    return _reserved.get() is slots
