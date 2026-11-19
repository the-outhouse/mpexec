import unittest

from mpexec import NONE, PARALLEL, TIMESLICED, Capabilities, probe
from mpexec.caps import _esp32_cores, _esp32_pinned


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

    def test_esp32_no_gil_unpinned_is_timesliced(self):
        # A GIL-off build that leaves _thread on the loop's core.
        caps = Capabilities("esp32", threads=True, gil=False, cores=2, pinned=False)
        self.assertEqual(TIMESLICED, caps.threading)

    def test_esp32_no_gil_pinned_is_parallel(self):
        caps = Capabilities("esp32", threads=True, gil=False, cores=2, pinned=True)
        self.assertEqual(PARALLEL, caps.threading)

    def test_no_thread_module_is_none(self):
        caps = Capabilities("esp8266", threads=False, gil=True, cores=1)
        self.assertEqual(NONE, caps.threading)
        self.assertFalse(caps.parallel)

    def test_flag_spins_only_on_rp2350(self):
        def caps(platform, machine):
            return Capabilities(platform, threads=True, gil=False, cores=2, machine=machine)
        self.assertTrue(caps("rp2", "Raspberry Pi Pico 2 W with RP2350").flag_spins)
        self.assertTrue(caps("rp2", "W6100-EVB-Pico2 with RP2350").flag_spins)
        self.assertTrue(caps("rp2", "Raspberry Pi Pico 2 W with RP2350-RISCV").flag_spins)
        self.assertFalse(caps("rp2", "W5500-EVB-Pico with RP2040").flag_spins)
        self.assertFalse(caps("esp32", "ESP32C5 module with ESP32-C5").flag_spins)
        self.assertFalse(caps("rp2", "").flag_spins)

    def test_probe_on_host(self):
        caps = probe()
        self.assertTrue(caps.threads)
        self.assertGreaterEqual(caps.cores, 1)
        self.assertIn(caps.threading, (PARALLEL, TIMESLICED))


class Esp32CoresTest(unittest.TestCase):

    def test_dual_core_esp32(self):
        self.assertEqual(2, _esp32_cores("Generic ESP32 module with ESP32"))

    def test_single_core_chip(self):
        self.assertEqual(1, _esp32_cores("ESP32C3 module with ESP32C3"))
        self.assertEqual(1, _esp32_cores("ESP32-C6 board with ESP32-C6"))

    def test_p4_with_c6_coprocessor_is_dual_core(self):
        # The board name mentions the C6 WiFi coprocessor; the MCU is the P4.
        self.assertEqual(2, _esp32_cores(
            "Generic ESP32P4 module with WiFi module of external ESP32C6 with ESP32P4"))

    def test_p4_pre_rev3_real_machine_string(self):
        # Seen on an Olimex ESP32-P4-DevKit, 1.29 PRE_REV3 build: two " with "s.
        self.assertEqual(2, _esp32_cores(
            "Generic ESP32P4 with pre revision 3 chip with ESP32-P4"))

    def test_no_with_falls_back_to_whole_string(self):
        self.assertEqual(1, _esp32_cores("ESP32S2"))
        self.assertEqual(2, _esp32_cores("ESP32S3"))


class Esp32PinnedTest(unittest.TestCase):

    def test_stock_p4_is_not_pinned(self):
        # Stock 1.29 PRE_REV3 image on the Olimex ESP32-P4-DevKit.
        self.assertFalse(_esp32_pinned(
            "Generic ESP32P4 with pre revision 3 chip with ESP32-P4"))

    def test_mpexec_parallel_p4_is_pinned(self):
        # firmware/esp32 build on the same board.
        self.assertTrue(_esp32_pinned(
            "Generic ESP32P4 with pre revision 3 chip, mpexec parallel with ESP32-P4"))


if __name__ == "__main__":
    unittest.main()
