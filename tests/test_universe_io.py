"""Input/Output tab: per-universe patch, routing, passthrough, network input."""

import asyncio
import socket
import unittest

import dmx_output
import universe_io
from universe_io import UniverseRouter


def patch(**by_universe):
    """Build a 4-universe patch list; kwargs like u1={...}."""
    rows = []
    for u in range(1, 5):
        row = universe_io.default_universe(u)
        row.update(by_universe.get(f"u{u}", {}))
        rows.append(row)
    return rows


class LegacyConfigTests(unittest.TestCase):
    def test_qlc_backend_patches_every_universe(self):
        rows = universe_io.universes_from_config({"backend": "qlc"})
        self.assertEqual([r["output"]["plugin"] for r in rows], ["qlc"] * 4)
        router = UniverseRouter()
        router.configure({"backend": "qlc"})
        self.assertTrue(router.uses_qlc)
        self.assertFalse(router.active)
        self.assertTrue(router.qlc_carries(1))
        self.assertTrue(router.qlc_carries(2048))

    def test_artnet_and_sacn_keep_offsets(self):
        rows = universe_io.universes_from_config(
            {"backend": "artnet", "artnet": {"target_ip": "10.0.0.5", "universe_offset": 3}}
        )
        self.assertEqual(rows[1]["output"], {"plugin": "artnet", "enabled": True, "ip": "10.0.0.5", "universe": 4})
        rows = universe_io.universes_from_config({"backend": "sacn", "sacn": {"universe_offset": 10}})
        self.assertEqual(rows[0]["output"]["universe"], 11)
        self.assertEqual(rows[0]["output"]["ip"], "")

    def test_usb_backend_patches_one_universe(self):
        rows = universe_io.universes_from_config(
            {"backend": "open_dmx", "usb": {"port": "COM3", "universe": 2}}
        )
        self.assertEqual([r["output"]["plugin"] for r in rows], ["none", "dmx_usb", "none", "none"])
        self.assertEqual(rows[1]["output"]["mode"], "open")
        self.assertEqual(rows[1]["output"]["port"], "COM3")

    def test_invalid_stored_patch_falls_back(self):
        rows = universe_io.universes_from_config(
            {"backend": "qlc", "universes": [{"universe": 1, "output": {"plugin": "bogus"}}]}
        )
        self.assertEqual(rows[0]["output"]["plugin"], "qlc")


class ValidationTests(unittest.TestCase):
    def test_defaults_and_names(self):
        rows = universe_io.clean_universes([{"universe": 2, "name": "  Hall  ", "output": {"plugin": "artnet"}}])
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1]["name"], "Hall")
        self.assertEqual(rows[1]["output"]["ip"], "255.255.255.255")
        self.assertEqual(rows[1]["output"]["universe"], 1)
        self.assertEqual(rows[0]["output"]["plugin"], "none")

    def test_rejects_bad_fields(self):
        for bad in (
            [{"universe": 9}],
            [{"universe": 1, "output": {"plugin": "artnet", "ip": "nope"}}],
            [{"universe": 1, "output": {"plugin": "sacn", "universe": 0}}],
            [{"universe": 1, "output": {"plugin": "dmx_usb", "mode": "fast"}}],
            [{"universe": 1, "input": {"plugin": "midi"}}],
            "not a list",
        ):
            with self.assertRaises(ValueError):
                universe_io.clean_universes(bad)

    def test_qlc_cannot_mix_with_direct(self):
        with self.assertRaises(ValueError) as ctx:
            universe_io.clean_universes(patch(u1={"output": {"plugin": "qlc"}}, u2={"output": {"plugin": "artnet"}}))
        self.assertIn("QLC+", str(ctx.exception))
        # A disabled direct output doesn't count.
        universe_io.clean_universes(
            patch(u1={"output": {"plugin": "qlc"}}, u2={"output": {"plugin": "artnet", "enabled": False}})
        )

    def test_one_dongle_per_universe(self):
        two_auto = patch(u1={"output": {"plugin": "dmx_usb"}}, u2={"output": {"plugin": "dmx_usb"}})
        with self.assertRaises(ValueError):
            universe_io.clean_universes(two_auto)
        same = patch(
            u1={"output": {"plugin": "dmx_usb", "port": "COM3"}},
            u2={"output": {"plugin": "dmx_usb", "port": "com3"}},
        )
        with self.assertRaises(ValueError):
            universe_io.clean_universes(same)
        ok = patch(
            u1={"output": {"plugin": "dmx_usb", "port": "COM3"}},
            u2={"output": {"plugin": "dmx_usb", "port": "COM4", "mode": "open"}},
        )
        rows = universe_io.clean_universes(ok)
        # No mode given: Open TX (Open DMX / FTDI) is the default.
        self.assertEqual(rows[0]["output"]["mode"], "open")
        self.assertEqual(universe_io.summary_backend(rows), "open_dmx")

    def test_input_same_as_output_loops(self):
        with self.assertRaises(ValueError):
            universe_io.clean_universes(
                patch(u1={"output": {"plugin": "artnet", "universe": 0}, "input": {"plugin": "artnet", "universe": 0}})
            )

    def test_apply_keeps_other_output_fields(self):
        current = {"backend": "qlc", "protected_channels": [1], "refresh_hz": 40}
        out = universe_io.apply_io_settings(
            current, {"refresh_hz": 30, "universes": patch(u3={"output": {"plugin": "sacn"}})}
        )
        self.assertEqual(out["protected_channels"], [1])
        self.assertEqual(out["refresh_hz"], 30.0)
        self.assertEqual(out["backend"], "sacn")
        self.assertEqual(out["universes"][2]["output"]["universe"], 3)
        with self.assertRaises(ValueError):
            universe_io.apply_io_settings(current, {"refresh_hz": 99})
        empty = universe_io.apply_io_settings(current, {"universes": patch()})
        self.assertEqual(empty["backend"], "none")


class RoutingTests(unittest.TestCase):
    def make(self, **kw):
        router = UniverseRouter()
        router.configure({"universes": patch(**kw), "refresh_hz": 40})
        return router

    def test_each_universe_goes_to_its_own_output(self):
        router = self.make(
            u1={"output": {"plugin": "artnet", "ip": "10.0.0.9", "universe": 7}},
            u2={"output": {"plugin": "sacn", "universe": 20}},
            u3={"output": {"plugin": "dmx_usb", "port": "COM5", "mode": "open"}},
        )
        self.assertTrue(router.active)
        self.assertFalse(router.uses_qlc)
        self.assertEqual(sorted(router.routes), [1, 2, 3])
        router.set_channel(1, 11)
        router.set_channel(513, 22)
        router.set_channel(1025, 33)
        router.set_channel(1537, 44)  # universe 4: nothing patched
        art = router.routes[1].build_packets()
        self.assertEqual(len(art), 1)
        self.assertEqual(art[0][1], ("10.0.0.9", dmx_output.ARTNET_PORT))
        self.assertEqual(universe_io.parse_artnet_dmx(art[0][0])[0], 7)
        self.assertEqual(universe_io.parse_artnet_dmx(art[0][0])[1][0], 11)
        sacn = router.routes[2].build_packets()
        self.assertEqual(len(sacn), 1)
        uni, data, cid = universe_io.parse_sacn_data(sacn[0][0])
        self.assertEqual((uni, data[0], cid), (20, 22, router.cid))
        self.assertEqual(sacn[0][1][0], "239.255.0.20")
        usb = router.routes[3]
        self.assertEqual(usb.backend, "open_dmx")
        self.assertEqual(usb.usb_universe(), 3)
        self.assertEqual(usb.usb_frame_data()[0], 33)
        self.assertEqual(router.frame(4)[0], 44)
        self.assertEqual(router.usb_universes(), [3])

    def test_disabled_output_does_not_run(self):
        router = self.make(u1={"output": {"plugin": "artnet", "enabled": False}})
        self.assertFalse(router.active)

    def test_qlc_only_carries_its_universes(self):
        router = self.make(u2={"output": {"plugin": "qlc"}})
        self.assertTrue(router.uses_qlc)
        self.assertFalse(router.qlc_carries(1))
        self.assertTrue(router.qlc_carries(513))

    def test_passthrough_merges_highest_value(self):
        router = self.make(
            u1={
                "output": {"plugin": "artnet", "ip": "127.0.0.1", "universe": 0},
                "input": {"plugin": "sacn", "universe": 5},
                "passthrough": True,
            },
            u2={"output": {"plugin": "artnet", "ip": "127.0.0.1", "universe": 1}, "input": {"plugin": "artnet", "universe": 9}},
        )
        router.routes[1].flush = lambda: None
        router.set_channel(1, 100)
        router.set_channel(2, 10)
        router.feed_input(1, bytes([50, 200, 7]), "10.0.0.2")
        buf = router.routes[1].buffers[1]
        self.assertEqual(list(buf[:3]), [100, 200, 7])
        self.assertEqual(list(router.frame(1)[:3]), [100, 200, 7])
        router.set_channel(2, 0)  # input still holds 200
        self.assertEqual(buf[1], 200)
        router.feed_input(1, bytes([0, 0, 0]))
        self.assertEqual(list(buf[:3]), [100, 0, 0])
        # No passthrough: input is only monitored.
        router.feed_input(2, bytes([255]))
        self.assertEqual(router.routes[2].buffers.get(2, bytearray(512))[0], 0)
        self.assertEqual(router.input_frame(2)[0], 255)
        status = {row["universe"]: row for row in router.status()}
        self.assertTrue(status[2]["input"]["live"])
        self.assertEqual(status[1]["input"]["source"], "")

    def test_input_packets_pick_their_universe_and_skip_own(self):
        router = self.make(
            u1={"output": {"plugin": "none"}, "input": {"plugin": "artnet", "universe": 3}},
            u2={"input": {"plugin": "sacn", "universe": 12}},
        )
        router.handle_artnet(dmx_output.build_artnet_dmx(3, 1, bytes([9, 8])), ("10.0.0.7", 6454))
        router.handle_artnet(dmx_output.build_artnet_dmx(4, 1, bytes([1])), ("10.0.0.7", 6454))
        self.assertEqual(router.input_frame(1)[:2], bytes([9, 8]))
        other = dmx_output.build_sacn_data(12, 1, bytes([77]), b"x" * 16)
        router.handle_sacn(other, ("10.0.0.8", 5568))
        self.assertEqual(router.input_frame(2)[0], 77)
        own = dmx_output.build_sacn_data(12, 2, bytes([1]), router.cid)
        router.handle_sacn(own, ("127.0.0.1", 5568))
        self.assertEqual(router.input_frame(2)[0], 77)
        router.handle_artnet(b"junk", ("1.2.3.4", 1))
        router.handle_sacn(b"junk" * 40, ("1.2.3.4", 1))

    def test_artnet_input_over_udp(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        router = self.make(u1={"input": {"plugin": "artnet", "universe": 2}})
        orig = universe_io.ARTNET_PORT
        universe_io.ARTNET_PORT = port

        async def scenario():
            await router.start_inputs()
            try:
                sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sender.sendto(dmx_output.build_artnet_dmx(2, 1, bytes([42, 43])), ("127.0.0.1", port))
                sender.close()
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if router.input_frame(1)[0]:
                        break
            finally:
                router.stop_inputs()

        try:
            asyncio.run(scenario())
        finally:
            universe_io.ARTNET_PORT = orig
        self.assertEqual(router.input_frame(1)[:2], bytes([42, 43]))
        self.assertEqual(router.status()[0]["input"]["source"], "127.0.0.1")


class ScanTests(unittest.TestCase):
    def test_usb_scan_sorts_dmx_first(self):
        class Port:
            def __init__(self, device, vid, description, serial=""):
                self.device, self.vid, self.description = device, vid, description
                self.serial_number, self.manufacturer, self.product = serial, "", ""

        class Mod:
            class tools:
                class list_ports:
                    @staticmethod
                    def comports():
                        return [
                            Port("COM1", 0x1234, "Bluetooth"),
                            Port("COM4", 0x0403, "USB Serial Port"),
                            Port("COM9", 0x0403, "FT232R USB UART", "AB0KT9HX"),
                            Port("COM7", 0x0403, "DMX USB PRO"),
                        ]

        orig = dmx_output._import_serial
        dmx_output._import_serial = lambda: Mod
        try:
            result = universe_io.scan_usb_devices()
        finally:
            dmx_output._import_serial = orig
        self.assertEqual([d["port"] for d in result["devices"]], ["COM7", "COM4", "COM9", "COM1"])
        self.assertEqual(result["devices"][2]["serial"], "AB0KT9HX")
        self.assertIn("127.0.0.1", universe_io.local_ipv4_addresses())


if __name__ == "__main__":
    unittest.main()
