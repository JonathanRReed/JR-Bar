import sys

import pytest

from jrbar import daemon_loop as dl


def test_serial_loop_orders_callbacks_and_cancels_timers(monkeypatch):
    loop = dl.DaemonLoop()
    monkeypatch.setattr(dl, "_application", loop)
    calls = []

    class Controller(dl.DaemonObject):
        def applicationDidFinishLaunching_(self, _):
            self.performSelectorOnMainThread_withObject_waitUntilDone_("ready:", "queued", False)
            canceled = dl.Timer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0, self, "bad:", None, False)
            canceled.invalidate()
            dl.Timer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0, self, "done:", "timer-data", False)

        def ready_(self, value):
            calls.append(value)

        def bad_(self, timer):
            raise AssertionError("canceled timer ran")

        def done_(self, timer):
            calls.append(timer.userInfo())
            loop.terminate_(self)

        def applicationWillTerminate_(self, _):
            calls.append("shutdown")

    loop.setDelegate_(Controller())
    loop.run()
    assert calls == ["queued", "timer-data", "shutdown"]
    assert not loop.queue and not loop.timers


@pytest.mark.skipif(sys.platform != "darwin", reason="CoreFoundation wake source")
def test_native_wait_source_drains_a_preexisting_wake_and_a_python_signal():
    import os
    import select
    import signal

    from jrbar.native_run_loop import WakeSource

    def drain(source):
        for _ in range(8):
            source.wait(0.1)
            if not select.select([source.read_fd], [], [], 0)[0]:
                return
        pytest.fail("the native wait left a wake byte pending")

    delivered = []
    previous = signal.signal(signal.SIGUSR2, lambda number, _: delivered.append(number))
    source = WakeSource()
    try:
        source.wake()
        drain(source)
        with pytest.raises(BlockingIOError):
            os.read(source.read_fd, 1)

        os.kill(os.getpid(), signal.SIGUSR2)
        drain(source)
        assert delivered == [signal.SIGUSR2]
        with pytest.raises(BlockingIOError):
            os.read(source.read_fd, 1)
    finally:
        source.close()
        signal.signal(signal.SIGUSR2, previous)
