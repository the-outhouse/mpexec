import os
import unittest
from unittest import mock

from click.testing import CliRunner

from tests import run_adhoc as ra


class PlanSyncTest(unittest.TestCase):

    def test_fresh_board_makes_dirs_and_copies_everything(self):
        local = {"/lib/mpexec/a.py": "1", "/lib/mpexec/b.py": "2"}
        mkdirs, copies, removes, rmdirs = ra.plan_sync(local, {}, [])
        self.assertEqual(["/lib", "/lib/mpexec"], mkdirs)
        self.assertEqual(["/lib/mpexec/a.py", "/lib/mpexec/b.py"], copies)
        self.assertEqual([], removes)
        self.assertEqual([], rmdirs)

    def test_existing_lib_isnt_made_again(self):
        mkdirs, _, _, _ = ra.plan_sync({"/lib/mpexec/a.py": "1"}, {}, [], ["/lib"])
        self.assertEqual(["/lib/mpexec"], mkdirs)

    def test_copies_only_changed_and_removes_stale(self):
        local = {"/lib/mpexec/a.py": "1", "/lib/mpexec/b.py": "new"}
        remote = {"/lib/mpexec/a.py": "1", "/lib/mpexec/b.py": "old",
                  "/lib/mpexec/gone.py": "x"}
        mkdirs, copies, removes, rmdirs = ra.plan_sync(local, remote, ["/lib/mpexec"])
        self.assertEqual([], mkdirs)
        self.assertEqual(["/lib/mpexec/b.py"], copies)
        self.assertEqual(["/lib/mpexec/gone.py"], removes)
        self.assertEqual([], rmdirs)

    def test_stale_subpackage_removed_deepest_first(self):
        local = {"/lib/mpexec/a.py": "1"}
        remote = {"/lib/mpexec/a.py": "1", "/lib/mpexec/old/x.py": "x",
                  "/lib/mpexec/old/deep/y.py": "y"}
        dirs = ["/lib/mpexec", "/lib/mpexec/old", "/lib/mpexec/old/deep"]
        _, copies, removes, rmdirs = ra.plan_sync(local, remote, dirs)
        self.assertEqual([], copies)
        self.assertEqual(["/lib/mpexec/old/deep/y.py", "/lib/mpexec/old/x.py"], removes)
        self.assertEqual(["/lib/mpexec/old/deep", "/lib/mpexec/old"], rmdirs)

    def test_new_subpackage_dir_made(self):
        local = {"/lib/mpexec/a.py": "1", "/lib/mpexec/sub/b.py": "2"}
        mkdirs, copies, _, _ = ra.plan_sync(local, {"/lib/mpexec/a.py": "1"}, ["/lib/mpexec"])
        self.assertEqual(["/lib/mpexec/sub"], mkdirs)
        self.assertEqual(["/lib/mpexec/sub/b.py"], copies)

    def test_local_lib_matches_src(self):
        local = ra.local_lib()
        self.assertIn("/lib/mpexec/executor.py", local)
        self.assertFalse(any(p.endswith((".md", ".pyc")) or "__pycache__" in p for p in local))


class StaleRootTest(unittest.TestCase):

    def test_removes_ad_hoc_copies_and_the_demo_main(self):
        root = {"/gc_race.py": "a", "/long_soak.py": "b", "/boot.py": "c",
                "/main.py": "demo", "/node.py": "d"}
        got = ra.stale_root(root, ["gc-race", "long-soak"], "demo", keep_main=False)
        self.assertEqual(["/gc_race.py", "/long_soak.py", "/main.py"], got)

    def test_keeps_a_main_that_isnt_the_demo(self):
        got = ra.stale_root({"/main.py": "app"}, [], "demo", keep_main=False)
        self.assertEqual([], got)

    def test_keep_main(self):
        got = ra.stale_root({"/main.py": "demo"}, [], "demo", keep_main=True)
        self.assertEqual([], got)


class MainArgsTest(unittest.TestCase):

    def test_literals_strings_and_keywords(self):
        pos, kw = ra.parse_main_args(["churn", "30", "live_n=500", "net=True", "cases=('a', 'b')"])
        self.assertEqual(["churn", 30], pos)
        self.assertEqual({"live_n": 500, "net": True, "cases": ("a", "b")}, kw)

    def test_positional_after_keyword_rejected(self):
        with self.assertRaises(ValueError):
            ra.parse_main_args(["n=1", "2"])

    def test_main_call(self):
        self.assertEqual("import gc_race; gc_race.main('churn', 30, live_n=500)",
                         ra.main_call("gc_race", ["churn", "30", "live_n=500"]))
        self.assertEqual("import grow_race; grow_race.main()", ra.main_call("grow_race", []))


class ModeTest(unittest.TestCase):

    def test_modes_of_the_real_scripts(self):
        self.assertEqual(ra.HOST, ra.mode_of("long-soak"))
        self.assertEqual(ra.HOST, ra.mode_of("rp2-core1-hazards"))
        self.assertEqual(ra.NETWORK, ra.mode_of("echo-stall"))
        self.assertEqual(ra.NETWORK, ra.mode_of("toe-poll"))
        self.assertEqual(ra.MAIN, ra.mode_of("gc-race"))
        self.assertEqual(ra.PLAIN, ra.mode_of("probe-caps"))

    def test_every_script_has_a_mode(self):
        names = ra.scripts()
        self.assertIn("scheduling-check", names)
        self.assertFalse(any(n.endswith("-host") for n in names))
        for n in names:
            self.assertIn(ra.mode_of(n), (ra.HOST, ra.NETWORK, ra.MAIN, ra.PLAIN))
        self.assertTrue(os.path.exists(os.path.join(ra.ADHOC, "long-soak-host.py")))

    def test_slug(self):
        self.assertEqual("raspberry-pi-pico-2-w-with-rp2350",
                         ra.slug("Raspberry Pi Pico 2 W with RP2350"))


class ReplayTest(unittest.TestCase):

    def test_uart_rate_is_not_a_replay(self):
        # 115200 baud flat out for the probe, and a little over.
        self.assertFalse(ra.is_replay(2304, 0.2))
        self.assertFalse(ra.is_replay(4000, 0.2))

    def test_replay_rates(self):
        # Seen on the D1 mini's CP2102: ~540 KB/s, ~62 KB in 1.5 s at the threshold.
        self.assertTrue(ra.is_replay(108000, 0.2))
        self.assertTrue(ra.is_replay(62000, 1.5))

    def test_scales_with_probe_length(self):
        self.assertFalse(ra.is_replay(5000, 0.3))
        self.assertTrue(ra.is_replay(5000, 0.2))

    def test_only_cp210x_ports_are_probed(self):
        with mock.patch.object(ra, "is_cp210x", return_value=False), \
                mock.patch.object(ra.serial, "Serial") as ser:
            ra.clear_replay("/dev/ttyACM0")
        ser.assert_not_called()

    def test_quiet_cp210x_port_is_left_alone(self):
        port = mock.MagicMock()
        port.__enter__.return_value.read.return_value = b""
        with mock.patch.object(ra, "is_cp210x", return_value=True), \
                mock.patch.object(ra.serial, "Serial", return_value=port), \
                mock.patch.object(ra.time, "sleep") as sleep:
            ra.clear_replay("/dev/ttyUSB0")
        sleep.assert_not_called()      # no reset, no boot wait


class CliTest(unittest.TestCase):

    def invoke(self, *argv):
        return CliRunner().invoke(ra.main, list(argv))

    def test_list(self):
        r = self.invoke("--list")
        self.assertEqual(0, r.exit_code)
        self.assertIn("rp2-core1-hazards", r.output)

    def test_name_required(self):
        r = self.invoke()
        self.assertEqual(2, r.exit_code)
        self.assertIn("NAME is required", r.output)

    def test_unknown_test(self):
        r = self.invoke("no-such-test")
        self.assertEqual(2, r.exit_code)
        self.assertIn("no tests/ad-hoc/no-such-test.py", r.output)

    def test_options_after_name_go_to_the_test(self):
        with mock.patch.object(ra, "run", return_value=3) as run:
            r = self.invoke("-d", "/dev/x", "--no-sync", "rp2-core1-hazards-host.py",
                            "--cases", "exc", "-d", "ignored", "--no-interrupt")
        self.assertEqual(3, r.exit_code)
        port, name, args, _ = run.call_args[0]
        self.assertEqual(("/dev/x", "rp2-core1-hazards"), (port, name))
        self.assertEqual(["--cases", "exc", "-d", "ignored", "--no-interrupt"], args)


if __name__ == "__main__":
    unittest.main()
