import unittest

from mpexec import NONE, PARALLEL, TIMESLICED, Capabilities, probe
from mpexec.caps import CUSTOM, MPEXEC, STOCK, _esp32_cores, _esp32_pinned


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


class FirmwareTest(unittest.TestCase):
    # machine and version strings as boards and images report them.

    def firmware(self, machine, version):
        return Capabilities("rp2", threads=True, gil=False, cores=2,
                            machine=machine, version=version).firmware

    def test_release_is_stock(self):
        self.assertEqual(STOCK, self.firmware(
            "Raspberry Pi Pico 2 W with RP2350", "v1.29.0 on 2026-08-24"))
        self.assertEqual(STOCK, self.firmware(
            "Generic ESP32 module with ESP32", "v1.28.0 on 2026-04-06 (GNU 14.2.0 MinSizeRel)"))

    def test_vendor_release_is_stock(self):
        self.assertEqual(STOCK, self.firmware(
            "W6100-EVB-Pico2 with RP2350", "v1.27.0-WIZnet on 2025-12-30 (GNU 13.2.1 MinSizeRel)"))

    def test_nightly_is_stock(self):
        self.assertEqual(STOCK, self.firmware(
            "Raspberry Pi Pico with RP2040", "v1.30.0-preview.86.g5b0b9fb5b5 on 2026-10-01"))

    def test_local_builds_are_custom(self):
        machine = "Raspberry Pi Pico 2 W with RP2350"
        self.assertEqual(CUSTOM, self.firmware(machine, "v1.29.0-dirty on 2026-11-15"))
        self.assertEqual(CUSTOM, self.firmware(machine, "v1.29.0-12.gfb3c5ba0c on 2026-11-15"))
        self.assertEqual(CUSTOM, self.firmware(machine, "v1.29.0-12.gfb3c5ba0c.dirty on 2026-11-15"))
        self.assertEqual(CUSTOM, self.firmware(machine, "fb3c5ba0ca on 2026-11-25"))
        self.assertEqual(CUSTOM, self.firmware(machine, "v1.27.0-WIZnet.dirty on 2025-12-30"))

    def test_dirty_nightly_is_custom(self):
        # makeversionhdr.py's ".dirty": "preview." alone doesn't make it stock.
        machine = "Raspberry Pi Pico with RP2040"
        self.assertEqual(CUSTOM, self.firmware(
            machine, "v1.30.0-preview.86.g5b0b9fb5b5.dirty on 2026-10-01"))
        self.assertEqual(CUSTOM, self.firmware(machine, "v1.30.0-preview.dirty on 2026-10-01"))

    def test_mpexec_builds_by_marker(self):
        self.assertEqual(MPEXEC, self.firmware(
            "Raspberry Pi Pico 2 W with RP2350, mpexec", "fb3c5ba0ca on 2026-11-25"))
        self.assertEqual(MPEXEC, self.firmware(
            "W5500-EVB-Pico with RP2040, mpexec", "85932cfca5-dirty on 2026-11-25"))
        self.assertEqual(MPEXEC, self.firmware(
            "Generic ESP32P4 with pre revision 3 chip, mpexec parallel with ESP32-P4",
            "v1.29.0-dirty on 2026-11-16"))
        self.assertEqual(MPEXEC, self.firmware(
            "Generic ESP32 module with ESP32, mpexec", "v1.29.0-mpexec.3 on 2026-11-28"))

    def test_none_on_cpython(self):
        self.assertIsNone(probe().firmware)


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

    def test_mpexec_marker_after_mcu(self):
        self.assertEqual(2, _esp32_cores("Generic ESP32 module with ESP32, mpexec"))
        self.assertEqual(2, _esp32_cores(
            "Generic ESP32P4 with pre revision 3 chip with ESP32-P4, mpexec"))
        self.assertEqual(1, _esp32_cores("ESP32C3 module with ESP32C3, mpexec"))

    def test_no_with_falls_back_to_whole_string(self):
        self.assertEqual(1, _esp32_cores("ESP32S2"))
        self.assertEqual(2, _esp32_cores("ESP32S3"))


class Esp32PinnedTest(unittest.TestCase):

    def test_stock_p4_is_not_pinned(self):
        # Stock 1.29 PRE_REV3 image on the Olimex ESP32-P4-DevKit.
        self.assertFalse(_esp32_pinned(
            "Generic ESP32P4 with pre revision 3 chip with ESP32-P4"))

    def test_stock_classic_esp32_is_not_pinned(self):
        self.assertFalse(_esp32_pinned("Generic ESP32 module with ESP32"))

    def test_mpexec_builds_are_pinned(self):
        # firmware/esp32 builds: the marker after the MCU name (.3 on), and
        # the older "mpexec parallel" board names (.1, .2).
        self.assertTrue(_esp32_pinned("Generic ESP32 module with ESP32, mpexec"))
        self.assertTrue(_esp32_pinned(
            "Generic ESP32P4 with pre revision 3 chip with ESP32-P4, mpexec"))
        self.assertTrue(_esp32_pinned(
            "Generic ESP32P4 with pre revision 3 chip, mpexec parallel with ESP32-P4"))
        self.assertTrue(_esp32_pinned("Generic ESP32 module, mpexec parallel with ESP32"))


if __name__ == "__main__":
    unittest.main()
