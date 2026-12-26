from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import MagicMock, call, patch
import json
import os
import struct
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from audio_backend import (  # noqa: E402
    AudioNode,
    DspSession,
    MeterSession,
    PipeWireBackend,
    RoutingResult,
)


def port(port_id: int, node_id: int, direction: str, channel: str) -> dict:
    return {
        "id": port_id,
        "type": "PipeWire:Interface:Port",
        "info": {
            "props": {
                "node.id": node_id,
                "port.direction": direction,
                "audio.channel": channel,
                "port.name": f"{direction}_{channel}",
            }
        },
    }


class RoutingTests(TestCase):
    def setUp(self) -> None:
        self.backend = PipeWireBackend()
        self.state = [
            port(100, 10, "out", "FL"),
            port(101, 10, "out", "FR"),
            port(200, 20, "in", "FL"),
            port(201, 20, "in", "FR"),
        ]

    def test_stereo_ports_are_paired_by_channel(self) -> None:
        outputs = self.backend.ports_for_node(self.state, 10, "out")
        inputs = self.backend.ports_for_node(self.state, 20, "in")
        pairs = self.backend.pair_ports(outputs, inputs)
        self.assertEqual([(a.id, b.id) for a, b in pairs], [(100, 200), (101, 201)])

    def test_mono_source_fans_out_to_stereo_target(self) -> None:
        state = [port(100, 10, "out", "MONO"), *self.state[2:]]
        outputs = self.backend.ports_for_node(state, 10, "out")
        inputs = self.backend.ports_for_node(state, 20, "in")
        pairs = self.backend.pair_ports(outputs, inputs)
        self.assertEqual([(a.id, b.id) for a, b in pairs], [(100, 200), (100, 201)])

    def test_existing_routes_are_reconstructed_from_graph_links(self) -> None:
        state = [
            *self.state,
            {
                "id": 300,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 100, "input-port-id": 200},
            },
            {
                "id": 301,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 101, "input-port-id": 201},
            },
        ]
        self.assertTrue(self.backend.route_is_active(state, 10, 20))

    def test_active_bus_routes_reconstructs_buttons_for_existing_links(self) -> None:
        state = [
            *self.state,
            port(110, 11, "out", "FL"),
            port(111, 11, "out", "FR"),
            port(210, 21, "in", "FL"),
            port(211, 21, "in", "FR"),
            {
                "id": 300,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 100, "input-port-id": 200},
            },
            {
                "id": 301,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 101, "input-port-id": 201},
            },
            {
                "id": 302,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 110, "input-port-id": 210},
            },
            {
                "id": 303,
                "type": "PipeWire:Interface:Link",
                "info": {"output-port-id": 111, "input-port-id": 211},
            },
        ]

        active = self.backend.active_bus_routes(
            state,
            [10, 11],
            {"A1": 20, "B1": 21},
        )

        self.assertEqual(active, {10: {"A1"}, 11: {"B1"}})

    @patch("audio_backend.shutil.which", return_value="/usr/bin/tool")
    @patch("audio_backend.subprocess.run")
    def test_set_route_creates_lingering_links(self, run, _which) -> None:
        with patch.object(self.backend, "graph_state", return_value=self.state):
            result = self.backend.set_route(10, 20, True)
        self.assertTrue(result.success)
        self.assertEqual(result.changed_links, 2)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [["pw-link", "100", "200"], ["pw-link", "101", "201"]])

    def test_routes_use_filter_output_when_intellipan_dsp_is_active(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        self.backend.dsp_sessions[10] = DspSession(process, 30, "viizeymix_intellipan_10")
        with patch.object(
            self.backend,
            "_set_route_direct",
            return_value=RoutingResult(True, "ok", 2),
        ) as direct:
            result = self.backend.set_route(10, 20, True)
        self.assertTrue(result.success)
        direct.assert_called_once_with(30, 20, True)

    def test_disabling_saved_route_removes_processed_and_direct_paths(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        self.backend.dsp_sessions[10] = DspSession(
            process,
            30,
            "viizeymix_intellipan_10",
        )
        with patch.object(
            self.backend,
            "_set_route_direct",
            side_effect=[
                RoutingResult(True, "filtered disconnected", 2),
                RoutingResult(True, "direct disconnected", 2),
            ],
        ) as direct:
            result = self.backend.set_route(10, 20, False)

        self.assertTrue(result.success)
        self.assertEqual(result.changed_links, 4)
        self.assertEqual(
            direct.call_args_list,
            [call(30, 20, False), call(10, 20, False)],
        )

    def test_application_playback_stream_is_an_input_source(self) -> None:
        node = AudioNode(
            42,
            "Firefox",
            "Firefox",
            "Stream/Output/Audio",
            "Firefox",
            "firefox",
            "AudioStream",
        )
        self.assertTrue(node.is_input_or_source)
        self.assertFalse(node.is_output)

    def test_application_stream_identity_survives_pipewire_node_recreation(self) -> None:
        first = AudioNode(
            100,
            "Firefox",
            "Firefox",
            "Stream/Output/Audio",
            "Firefox",
            "firefox",
            "AudioStream",
        )
        replacement = AudioNode(
            272,
            "Firefox",
            "Firefox",
            "Stream/Output/Audio",
            "Firefox",
            "firefox",
            "A different tab title",
        )
        self.assertEqual(first.persistence_key, replacement.persistence_key)
        self.assertEqual(first.persistence_key, "stream/output/audio:firefox")

    def test_enabling_intellipan_migrates_existing_routes_through_filter(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        session = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.set_intellipan_state(10, "Color", -0.5, 0.25, {})
        with (
            patch.object(
                self.backend,
                "ensure_intellipan_dsp",
                return_value=(session, RoutingResult(True, "ready")),
            ),
            patch.object(
                self.backend,
                "_set_route_direct",
                return_value=RoutingResult(True, "ok", 2),
            ) as direct,
            patch.object(
                self.backend,
                "write_intellipan_control",
                return_value=RoutingResult(True, "updated"),
            ),
        ):
            result = self.backend.set_intellipan_dsp(10, "Color", -0.5, 0.25, [20])
        self.assertTrue(result.success)
        self.assertEqual(direct.call_args_list, [call(30, 20, True), call(10, 20, False)])

    def test_resetting_one_mode_keeps_other_active_mode_running(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        session = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.dsp_sessions[10] = session
        self.backend.set_intellipan_state(10, "Color", -0.5, 0.25, {})
        self.backend.set_intellipan_state(10, "Modulation", 0.0, 0.0, {})
        with (
            patch.object(
                self.backend,
                "ensure_intellipan_dsp",
                return_value=(session, RoutingResult(True, "ready")),
            ),
            patch.object(
                self.backend,
                "write_intellipan_control",
                return_value=RoutingResult(True, "updated"),
            ) as write,
            patch.object(self.backend, "deactivate_intellipan_dsp") as deactivate,
        ):
            result = self.backend.set_intellipan_dsp(10, "Modulation", 0.0, 0.0, [20])
        self.assertTrue(result.success)
        write.assert_called_once_with(session, "Modulation", 0.0, 0.0)
        deactivate.assert_not_called()

    def test_resetting_last_active_mode_bypasses_processor(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        self.backend.dsp_sessions[10] = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.set_intellipan_state(10, "Position", 0.0, 0.0, {})
        with patch.object(
            self.backend,
            "deactivate_intellipan_dsp",
            return_value=RoutingResult(True, "bypassed"),
        ) as deactivate:
            result = self.backend.set_intellipan_dsp(10, "Position", 0.0, 0.0, [20])
        self.assertTrue(result.success)
        deactivate.assert_called_once_with(10, [20])

    def test_enabling_gate_migrates_existing_routes_through_filter(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        session = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.set_gate_state(10, {"enabled": True, "threshold_db": -40.0})
        with (
            patch.object(
                self.backend,
                "ensure_intellipan_dsp",
                return_value=(session, RoutingResult(True, "ready")),
            ),
            patch.object(
                self.backend,
                "_set_route_direct",
                return_value=RoutingResult(True, "ok", 2),
            ) as direct,
            patch.object(
                self.backend,
                "write_gate_control",
                return_value=RoutingResult(True, "updated"),
            ),
        ):
            result = self.backend.set_gate_dsp(10, [20])
        self.assertTrue(result.success)
        self.assertEqual(direct.call_args_list, [call(30, 20, True), call(10, 20, False)])

    def test_neutral_intellipan_does_not_bypass_active_gate(self) -> None:
        process = MagicMock()
        process.poll.return_value = None
        session = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.dsp_sessions[10] = session
        self.backend.set_gate_state(10, {"enabled": True})
        self.backend.set_intellipan_state(10, "Color", 0.0, 0.0, {})
        with (
            patch.object(
                self.backend,
                "ensure_intellipan_dsp",
                return_value=(session, RoutingResult(True, "ready")),
            ),
            patch.object(
                self.backend,
                "write_intellipan_control",
                return_value=RoutingResult(True, "updated"),
            ) as write,
            patch.object(self.backend, "deactivate_intellipan_dsp") as deactivate,
        ):
            result = self.backend.set_intellipan_dsp(10, "Color", 0.0, 0.0, [20])
        self.assertTrue(result.success)
        write.assert_called_once_with(session, "Color", 0.0, 0.0)
        deactivate.assert_not_called()

    def test_virtual_sink_is_not_shown_as_a_physical_output(self) -> None:
        node = AudioNode(31, "viizeymix_b1", "B1", "Audio/Sink", "", "", "")
        self.assertTrue(node.is_output)
        self.assertTrue(node.is_viizeymix_bus)
        self.assertEqual(node.virtual_bus_code, "B1")

    def test_virtual_bus_source_is_identified_as_part_of_the_bus(self) -> None:
        node = AudioNode(
            32,
            "viizeymix_b1_source",
            "B1",
            "Audio/Source",
            "",
            "",
            "",
        )
        self.assertFalse(node.is_output)
        self.assertTrue(node.is_viizeymix_bus)
        self.assertEqual(node.virtual_bus_code, "B1")

    @patch("audio_backend.shutil.which", return_value="/usr/bin/pactl")
    @patch("audio_backend.subprocess.run")
    def test_virtual_buses_publish_selectable_capture_sources(self, run, _which) -> None:
        self.backend.backend_binary = Path(sys.executable)
        run.side_effect = [
            MagicMock(
                stdout=(
                    "40\tviizeymix_b1\tPipeWire\n"
                    "41\tviizeymix_b2\tPipeWire\n"
                    "42\tviizeymix_b3\tPipeWire\n"
                )
            ),
            MagicMock(stdout="40\tviizeymix_b1.monitor\tPipeWire\n"),
            MagicMock(stdout="100\n"),
            MagicMock(stdout="101\n"),
            MagicMock(stdout="102\n"),
        ]

        self.assertEqual(self.backend.ensure_virtual_buses(), [])
        commands = [item.args[0] for item in run.call_args_list]
        self.assertEqual(commands[0], ["pactl", "list", "short", "sinks"])
        self.assertEqual(commands[1], ["pactl", "list", "short", "sources"])
        self.assertEqual(
            commands[2],
            [
                "pactl",
                "load-module",
                "module-remap-source",
                "master=viizeymix_b1.monitor",
                "source_name=viizeymix_b1_source",
                "source_properties=device.description=ViiZeyMix-B1-Stream-Mix",
                "channels=2",
                "channel_map=front-left,front-right",
                "master_channel_map=front-left,front-right",
                "remix=no",
            ],
        )
        self.assertEqual(len(commands), 5)

    @patch("audio_backend.shutil.which", return_value="/usr/bin/pactl")
    @patch("audio_backend.subprocess.run")
    def test_existing_virtual_capture_sources_are_not_duplicated(self, run, _which) -> None:
        self.backend.backend_binary = Path(sys.executable)
        run.side_effect = [
            MagicMock(
                stdout=(
                    "40\tviizeymix_b1\tPipeWire\n"
                    "41\tviizeymix_b2\tPipeWire\n"
                    "42\tviizeymix_b3\tPipeWire\n"
                )
            ),
            MagicMock(
                stdout=(
                    "50\tviizeymix_b1_source\tPipeWire\n"
                    "51\tviizeymix_b2_source\tPipeWire\n"
                    "52\tviizeymix_b3_source\tPipeWire\n"
                )
            ),
        ]

        self.assertEqual(self.backend.ensure_virtual_buses(), [])
        self.assertEqual(run.call_count, 2)

    def test_startup_config_creates_every_bus_and_source(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pipewire-pulse.conf.d" / "buses.conf"
            self.backend.startup_config_path = path
            self.assertIsNone(self.backend.install_startup_config())
            content = path.read_text(encoding="utf-8")
            for code in ("b1", "b2", "b3"):
                self.assertIn(f"module-null-sink sink_name=viizeymix_{code} ", content)
                self.assertIn(
                    f"master=viizeymix_{code}.monitor source_name=viizeymix_{code}_source ",
                    content,
                )
            # A sound server must still start if a bus cannot be created.
            self.assertEqual(content.count("load-module"), 6)
            self.assertEqual(content.count("[ nofail ]"), 6)

            with patch("audio_backend.os.replace") as replace:
                self.assertIsNone(self.backend.install_startup_config())
                replace.assert_not_called()

    def test_startup_config_failure_is_reported(self) -> None:
        with TemporaryDirectory() as directory:
            blocker = Path(directory) / "file"
            blocker.write_text("", encoding="utf-8")
            self.backend.startup_config_path = blocker / "buses.conf"
            self.assertIn("start at login", self.backend.install_startup_config() or "")

    def test_sink_monitor_is_identified_for_real_output_metering(self) -> None:
        node = AudioNode(
            32,
            "alsa_output.usb-headset.monitor",
            "Monitor of Headset",
            "Audio/Source",
            "",
            "",
            "",
        )
        self.assertTrue(node.is_monitor)
        self.assertFalse(node.is_output)

    @patch("audio_backend.subprocess.run")
    def test_volume_uses_explicit_four_times_gain_limit(self, run) -> None:
        self.backend.set_volume(42, 2.25)
        self.assertEqual(
            run.call_args.args[0],
            ["wpctl", "set-volume", "42", "2.2500", "--limit", "4.0"],
        )

    @patch("audio_backend.subprocess.run")
    def test_existing_boosted_volume_is_read_back(self, run) -> None:
        run.return_value = MagicMock(stdout="Volume: 1.500 [MUTED]\n")
        self.assertEqual(self.backend.get_volume(42), 1.5)

    @patch("audio_backend.os.read")
    def test_meter_converts_real_f32_peak_to_dbfs_height(self, read) -> None:
        process = MagicMock()
        process.poll.return_value = None
        process.stdout.fileno.return_value = 77
        read.side_effect = [
            struct.pack("=4f", 0.0, 0.5, -0.25, 0.1),
            BlockingIOError(),
        ]
        self.backend.meter_sessions[42] = MeterSession(process=process)
        level = self.backend.read_meter_level(42)
        self.assertIsNotNone(level)
        self.assertAlmostEqual(level, 0.8997, places=3)

    @patch("audio_backend.os.set_blocking")
    @patch("audio_backend.subprocess.Popen")
    @patch("audio_backend.shutil.which", return_value="/usr/bin/pw-cat")
    def test_meter_targets_unique_source_serial_for_reconnection(
        self, _which, popen, _set_blocking
    ) -> None:
        process = MagicMock()
        process.poll.return_value = None
        process.stdout.fileno.return_value = 77
        popen.return_value = process
        node = AudioNode(
            272,
            "Firefox",
            "",
            "Stream/Output/Audio",
            "Firefox",
            "firefox",
            "AudioStream",
        )

        meter_state = [
            {
                "id": 900,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"node.name": "viizeymix_meter_272"}},
            },
            port(901, 900, "in", "FL"),
            port(902, 900, "in", "FR"),
        ]
        source_state = [
            {
                "id": 272,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"object.serial": 812}},
            }
        ]
        with (
            patch.object(
                self.backend,
                "graph_state",
                side_effect=[source_state, meter_state],
            ),
        ):
            self.assertTrue(self.backend.start_meter(node))

        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("--target") + 1], "812")
        properties = json.loads(command[command.index("--properties") + 1])
        self.assertNotIn("node.autoconnect", properties)
        self.assertTrue(properties["node.passive"])
        self.assertEqual(properties["node.name"], "viizeymix_meter_272")

    def test_node_serial_does_not_confuse_global_id_with_target_serial(self) -> None:
        state = [
            {
                "id": 272,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"object.serial": "812"}},
            }
        ]
        self.assertEqual(self.backend.node_serial(state, 272), "812")
        self.assertIsNone(self.backend.node_serial(state, 999))

    def test_hardware_bus_assignments_persist_by_stable_node_name(self) -> None:
        with TemporaryDirectory() as directory:
            self.backend.config_path = Path(directory) / "config.json"
            expected = {"A1": "alsa_output.usb-headset", "A2": "alsa_output.hdmi"}
            self.backend.save_bus_assignments(expected)
            self.assertEqual(self.backend.load_bus_assignments(), expected)

    def test_channel_profile_and_bus_assignments_share_one_config(self) -> None:
        with TemporaryDirectory() as directory:
            self.backend.config_path = Path(directory) / "config.json"
            profile = {
                "fader_percent": 72,
                "gain_tenths": 25,
                "muted": False,
                "routes": ["A1", "B1"],
                "gate": {"enabled": True, "amount": 4.0},
            }
            key = "stream/output/audio:firefox"
            self.backend.save_channel_profile(key, profile)
            self.backend.save_bus_assignments({"A1": "alsa_output.usb-headset"})
            self.assertEqual(self.backend.load_channel_profiles()[key], profile)
            self.assertEqual(
                self.backend.load_bus_assignments(),
                {"A1": "alsa_output.usb-headset"},
            )

    def test_stale_intellipan_processors_are_stopped_after_source_disappears(self) -> None:
        process = MagicMock()
        self.backend.dsp_sessions[10] = DspSession(process, 30, "viizeymix_intellipan_10")
        self.backend.dsp_sessions[11] = DspSession(process, 31, "viizeymix_intellipan_11")
        with patch.object(self.backend, "stop_intellipan_dsp") as stop:
            self.backend.cleanup_dsp_sessions({11})
        stop.assert_called_once_with(10)

    def test_native_helper_can_be_resolved_from_packaging_override(self) -> None:
        with TemporaryDirectory() as directory:
            helper = Path(directory) / "viizeymix-backend"
            helper.write_text("#!/bin/sh\n", encoding="utf-8")
            helper.chmod(0o755)
            with patch.dict(os.environ, {"VIIZEYMIX_LIBEXEC_DIR": directory}):
                backend = PipeWireBackend()
            self.assertEqual(backend.backend_binary, helper)

    def test_missing_native_helper_records_demo_mode_reason(self) -> None:
        self.backend.backend_binary = Path("/definitely/missing/viizeymix-backend")
        nodes = self.backend.enumerate_nodes()
        self.assertTrue(nodes)
        self.assertTrue(all(node.is_demo for node in nodes))
        self.assertIn("was not found", self.backend.last_discovery_error or "")


if __name__ == "__main__":
    main()
