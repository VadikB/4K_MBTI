import threading
import time

from Api.llm.priority import Priority, PrioritySlots, shared_slots, using_priority


def test_waiting_work_is_selected_reply_preparation_analysis_without_preemption():
    slots = PrioritySlots(1)
    assert slots.acquire(blocking=False)
    completed = []
    threads = []
    for label, priority in [('analysis', Priority.ANALYSIS), ('prepare', Priority.PREPARATION), ('reply', Priority.REPLY)]:
        def work(label=label, priority=priority):
            with using_priority(priority):
                assert slots.acquire(timeout=5)
                completed.append(label)
                slots.release()
        thread = threading.Thread(target=work)
        thread.start()
        threads.append(thread)
    deadline = time.monotonic() + 5
    while True:
        with slots._condition:
            if len(slots._waiting) == 3:
                break
        assert time.monotonic() < deadline
        threading.Event().wait(.001)
    assert completed == []  # Выполняющийся запрос сохраняет слот.
    slots.release()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
    assert completed == ['reply', 'prepare', 'analysis']


def test_timeout_does_not_consume_or_release_another_request_slot():
    slots = PrioritySlots(1)
    assert slots.acquire(blocking=False)
    with using_priority(Priority.REPLY):
        assert not slots.acquire(timeout=.001)
    assert slots._waiting == []
    assert not slots.acquire(blocking=False)
    slots.release()
    assert slots.acquire(blocking=False)
    slots.release()


def test_gate_is_shared_between_gateway_instances():
    from Api.llm.deepseek_gateway import DeepSeekGateway
    a, b = DeepSeekGateway(api_keys=[]), DeepSeekGateway(api_keys=[])
    assert a.request_slots is b.request_slots
    assert shared_slots(2) is shared_slots(2)


def test_durable_waiters_participate_before_a_worker_can_start_them():
    slots=PrioritySlots(1)
    assert slots.acquire(blocking=False)
    slots.register('analysis',Priority.ANALYSIS)
    slots.register('prepare',Priority.PREPARATION)
    slots.register('reply',Priority.REPLY)
    assert not slots.take('reply')
    slots.release()
    assert not slots.take('prepare')
    assert slots.take('reply')
    slots.release()
    assert slots.take('prepare')
    slots.release()
    slots.unregister('analysis')
    assert slots._waiting==[]
    assert slots.acquire(blocking=False)
    slots.release()


def test_dispatcher_notification_only_wakes_worker(monkeypatch):
    from Api.assessment.worker import Dispatcher

    dispatcher = Dispatcher()

    def unexpected_sync(**_options):
        raise AssertionError("request thread opened the durable queue")

    monkeypatch.setattr(dispatcher, "sync", unexpected_sync)
    dispatcher.notify()
    assert dispatcher.wake.is_set()
