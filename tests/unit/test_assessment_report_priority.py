"""Многошаговый отчёт уступает ожидающей живой реплике между обращениями."""
import threading
from contextlib import contextmanager
from Api.assessment import worker
from Api.llm.priority import PrioritySlots,owns_slot


def test_report_does_not_reserve_slot_across_its_generation_and_validation(monkeypatch):
    dispatcher=worker.Dispatcher();dispatcher.slots=PrioritySlots(1)
    slots=dispatcher.slots;trace=[];foreground_done=threading.Event()
    slots.register('report',3);assert slots.take('report')
    monkeypatch.setattr(dispatcher,'sync',lambda:None)
    def foreground():
        assert slots.take('foreground')
        trace.append('foreground');slots.release();foreground_done.set()
    @contextmanager
    def request():
        assert slots.acquire(timeout=2)
        try:yield
        finally:slots.release()
    def process(*args):
        assert not owns_slot(slots)
        with request():
            trace.append('generation');slots.register('foreground',1)
        t=threading.Thread(target=foreground);t.start()
        assert foreground_done.wait(2)
        with request():trace.append('validation')
        t.join(2)
    monkeypatch.setattr(worker,'process',process)
    dispatcher.run_job({'kind':'report','priority':3,'id':'report'})
    assert trace==['generation','foreground','validation']
    slots.register('next',1);assert slots.take('next');slots.release()
