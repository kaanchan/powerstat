"""Regression tests for issue #6 / PR 19: speech from two threads must not overlap, get lost or end monitoring.

The stand-in copies the pyttsx3 behaviour that caused the fault: init() hands every caller the same engine
state, and runAndWait() raises RuntimeError when another thread is already inside it.
"""
import contextlib
import io
import threading
import time
import unittest
from unittest.mock import patch

import power_status as ps

STARTUP = "Power monitoring started. Current state: AC Power"
CHANGED = "Power state changed: Battery"
CURRENT = "Current power state: Battery"


class FakeSpeech:
    """Stand-in for the pyttsx3 module."""

    def __init__(self, hold=None, fail=None):
        self.hold = hold              # text that stays "being spoken" until release is set
        self.fail = fail              # text whose playback raises
        self.release = threading.Event()
        self.holding = threading.Event()
        self.spoken = []              # texts spoken to the end, in order
        self._in_loop = False

    def init(self):
        return FakeEngine(self)


class FakeEngine:
    def __init__(self, speech):
        self.speech = speech
        self.text = None

    def say(self, text):
        self.text = text

    def runAndWait(self):
        speech = self.speech
        if speech._in_loop:
            raise RuntimeError("run loop already started")
        speech._in_loop = True
        try:
            if self.text == speech.fail:
                raise OSError("audio device lost")
            if self.text == speech.hold:
                speech.holding.set()
                speech.release.wait(timeout=10)
            speech.spoken.append(self.text)
        finally:
            speech._in_loop = False


class TestSpeechSerialization(unittest.TestCase):
    def start_monitor(self, speech):
        """Run the real monitoring loop on its own thread against the speech stand-in."""
        self.power = 'AC Power'
        self.polls = 0
        self.crash = None
        self.control = {'interval': 0.01}

        def fake_power():
            self.polls += 1
            return self.power

        for patcher in (patch.object(ps, 'pyttsx3', speech),
                        patch.object(ps, 'get_power_status', side_effect=fake_power),
                        contextlib.redirect_stdout(io.StringIO())):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)

        monitor = ps.PowerMonitor(control_state=self.control, console_output=False)

        def run():
            try:
                monitor.run()
            except Exception as error:
                self.crash = error

        loop = threading.Thread(target=run, daemon=True)
        loop.start()

        def shut_down():
            monitor.stop()
            speech.release.set()
            loop.join(timeout=5)
        self.addCleanup(shut_down)

    def wait_until(self, condition, message):
        deadline = time.time() + 5
        while time.time() < deadline:
            self.assertIsNone(self.crash, "monitoring was ended by a speech error")
            if condition():
                return
            time.sleep(0.005)
        self.fail(message)

    def wait_for_polls(self, count):
        target = self.polls + count
        self.wait_until(lambda: self.polls >= target, "monitoring stopped polling")

    def test_power_change_and_c_key_during_startup_message_are_spoken_after_it(self):
        speech = FakeSpeech(hold=STARTUP)
        self.start_monitor(speech)
        self.wait_until(speech.holding.is_set, "start-up message was never spoken")

        self.power = 'Battery'
        self.wait_for_polls(3)
        self.control['say_current'] = True
        self.wait_for_polls(3)
        speech.release.set()

        self.wait_until(lambda: len(speech.spoken) >= 4, f"an announcement was lost: {speech.spoken}")
        self.assertEqual(speech.spoken, ["Voice engine ready", STARTUP, CHANGED, CURRENT])

    def test_speech_error_does_not_end_monitoring_or_later_speech(self):
        speech = FakeSpeech(fail=CHANGED)
        self.start_monitor(speech)
        self.wait_until(lambda: STARTUP in speech.spoken, "start-up message was never spoken")

        self.power = 'Battery'
        self.wait_for_polls(3)
        self.control['say_current'] = True

        self.wait_until(lambda: CURRENT in speech.spoken, "speech did not recover after an error")

    def test_monitoring_continues_while_an_announcement_hangs(self):
        speech = FakeSpeech(hold=CHANGED)
        self.start_monitor(speech)
        self.wait_until(lambda: STARTUP in speech.spoken, "start-up message was never spoken")

        self.power = 'Battery'
        self.wait_until(speech.holding.is_set, "power change was never spoken")
        self.wait_for_polls(3)


if __name__ == '__main__':
    unittest.main()
