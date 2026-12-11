"""Concurrent AS fanouts may expose pairs in a different order than SQL creation."""
from contextlib import nullcontext
from uuid import uuid4
from Api.assessment import worker
from Api.llm.priority import PrioritySlots


def test_older_sql_row_does_not_block_previously_registered_other_as(monkeypatch):
    dispatcher=worker.Dispatcher();dispatcher.slots=PrioritySlots(1)
    unblocked,waiting=uuid4(),uuid4()
    dispatcher.slots.register(str(waiting),3)  # AS2 waited while AS1's prior pair ran
    dispatcher.slots.register(str(unblocked),3)  # next AS1 pair only now became eligible
    monkeypatch.setattr(dispatcher,'sync',lambda:[{'id':unblocked,'priority':3},{'id':waiting,'priority':3}])
    monkeypatch.setattr(worker.database,'get_connection',lambda:nullcontext(object()))
    claimed=[]
    def claim(c,identity):claimed.append(identity);return None
    monkeypatch.setattr(worker,'claim',claim)
    monkeypatch.setattr(dispatcher.wake,'wait',lambda *_:dispatcher.stop_event.set())
    dispatcher.run()
    assert claimed==[waiting]
    assert dispatcher.slots.take(str(unblocked))
    dispatcher.slots.release()
