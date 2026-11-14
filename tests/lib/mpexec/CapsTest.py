import unittest

from mpexec import NONE, PARALLEL, TIMESLICED, Capabilities, probe


class CapabilitiesTest(unittest.TestCase):

    def test_rp2_is_parallel(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2)
        self.assertEqual(PARALLEL, caps.threading)
        self.assertTrue(caps.parallel)

    def test_esp32_with_gil_is_timesliced(self):
        caps = Capabilities("esp32", threads=True, gil=True, cores=2)
        self.assertEqual(TIMESLICED, caps.threading)
        self.assertFalse(caps.parallel)

    def test_no_gil_but_one_core_is_timesliced(self):
        caps = Capabilities("esp32", threads=True, gil=False, cores=1)
        self.assertEqual(TIMESLICED, caps.threading)

    def test_no_thread_module_is_none(self):
        caps = Capabilities("esp8266", threads=False, gil=True, cores=1)
        self.assertEqual(NONE, caps.threading)
        self.assertFalse(caps.parallel)

    def test_probe_on_host(self):
        caps = probe()
        self.assertTrue(caps.threads)
        self.assertGreaterEqual(caps.cores, 1)
        self.assertIn(caps.threading, (PARALLEL, TIMESLICED))


if __name__ == "__main__":
    unittest.main()
