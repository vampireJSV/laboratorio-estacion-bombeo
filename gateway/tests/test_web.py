import asyncio
import json
import unittest
from datetime import datetime, timezone

from gateway import config
from gateway.hub import Hub
from gateway.live import LiveState
from gateway.model import Quality, Sample
from gateway.web import WebServer, history_bucket_s, meta, parse_history_args, parse_trace_args

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)


class HistoryArgs(unittest.TestCase):
    def test_defaults_and_valid_values(self):
        self.assertEqual(parse_history_args({"variable": ["level"]}), ("level", 10))
        self.assertEqual(parse_history_args({"variable": ["pressure"], "minutes": ["1440"]}), ("pressure", 1440))

    def test_rejects_unknown_variable_and_bad_minutes(self):
        for q in ({"variable": ["x'; DROP TABLE alarms;--"]}, {}, {"variable": ["level"], "minutes": ["0"]},
                  {"variable": ["level"], "minutes": ["1441"]}, {"variable": ["level"], "minutes": ["abc"]},
                  {"variable": ["level"], "minutes": ["1.5"]}):
            with self.assertRaises(ValueError, msg=str(q)):
                parse_history_args(q)

    def test_bucket_never_exceeds_the_point_budget(self):
        for minutes in (1, 2, 10, 60, 360, 1440):
            self.assertGreaterEqual(history_bucket_s(minutes), 1.0)
            self.assertLessEqual(minutes * 60 / history_bucket_s(minutes), 300 + 1e-9)


class TraceArgs(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_trace_args({"device": ["modbus-plc"], "variable": ["level"]}), ("modbus-plc", "level", 10))
        self.assertEqual(parse_trace_args({"device": ["mqtt-sensors"], "variable": ["flow_in"], "n": ["200"]})[2], 200)

    def test_rejects_unknown_combinations_and_bad_n(self):
        for q in ({}, {"device": ["modbus-plc"]}, {"device": ["x"], "variable": ["level"]},
                  {"device": ["mqtt-sensors"], "variable": ["setpoint"]},  # MQTT no publica la consigna
                  {"device": ["modbus-plc"], "variable": ["level'; DROP TABLE alarms;--"]},
                  {"device": ["modbus-plc"], "variable": ["level"], "n": ["0"]},
                  {"device": ["modbus-plc"], "variable": ["level"], "n": ["201"]},
                  {"device": ["modbus-plc"], "variable": ["level"], "n": ["x"]}):
            with self.assertRaises(ValueError, msg=str(q)):
                parse_trace_args(q)


class Meta(unittest.TestCase):
    def test_meta_describes_config(self):
        m = meta()
        self.assertEqual({d["id"] for d in m["devices"]}, set(config.catalog()))
        self.assertIn("level", m["variables"])
        self.assertTrue(any(t["rule"] == "level_high" and t["limit"] == 90.0 for t in m["thresholds"]))
        json.dumps(m)  # serializable


async def http(port: int, request: bytes, read_all: bool = True) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(-1), 5) if read_all else b""
    writer.close()
    return data


class Server(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = Hub(config.catalog())
        self.live = LiveState()
        self.hub.attach_live(self.live)
        settings = config.Settings.from_env()
        settings = type(settings)(**{**settings.__dict__, "web_host": "127.0.0.1", "web_port": 0})
        self.web = WebServer(self.hub, self.live, settings)
        self.server = await self.web.start()
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        await asyncio.wait_for(self.web.stop(self.server), 5)

    async def get(self, path: str) -> tuple[str, dict, bytes]:
        raw = await http(self.port, f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        return lines[0], dict(l.split(": ", 1) for l in lines[1:]), body

    async def test_static_pages_and_security_headers(self):
        for path, ctype in (("/", "text/html"), ("/app.js", "text/javascript"), ("/style.css", "text/css")):
            status, headers, body = await self.get(path)
            self.assertIn("200", status)
            self.assertTrue(headers["Content-Type"].startswith(ctype))
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertGreater(len(body), 100)

    async def test_page_has_no_inline_script_style_or_external_resources(self):
        _, _, body = await self.get("/")
        html = body.decode()
        self.assertNotIn("style=", html)
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)
        self.assertEqual(html.count("<script"), 1)
        self.assertIn('<script src="/app.js">', html)

    async def test_only_get_and_no_path_traversal(self):
        raw = await http(self.port, b"POST /api/state HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertIn(b"405", raw.split(b"\r\n")[0])
        status, _, _ = await self.get("/../../etc/passwd")
        self.assertIn("404", status)
        status, _, _ = await self.get("/static/app.js")
        self.assertIn("404", status)
        raw = await http(self.port, b"basura\r\n\r\n")  # petición mal formada: se cierra sin responder ni romper nada
        self.assertEqual(raw, b"")
        status, _, _ = await self.get("/api/state")
        self.assertIn("200", status)  # el servidor sigue vivo

    async def test_state_reflects_hub(self):
        self.hub.source_up("modbus-plc", T0)
        self.hub.emit(Sample("modbus-plc", "level", 42.5, Quality.GOOD, T0))
        _, _, body = await self.get("/api/state")
        j = json.loads(body)
        self.assertEqual(j["devices"], {"modbus-plc": "up"})
        self.assertEqual(j["samples"][0]["value"], 42.5)

    async def test_stats_reflect_counters_and_buffer(self):
        self.hub.emit(Sample("modbus-plc", "level", 1.0, Quality.GOOD, T0))
        self.hub.emit(Sample("modbus-plc", "level", None, Quality.BAD, T0))
        self.hub.source_up("opcua-station", T0)
        _, _, body = await self.get("/api/stats")
        j = json.loads(body)
        self.assertEqual(j["devices"]["modbus-plc"]["received"], 2)
        self.assertEqual(j["devices"]["modbus-plc"]["by_quality"], {"good": 1, "bad": 1})
        self.assertEqual(j["devices"]["opcua-station"]["state"], "up")
        self.assertEqual(j["devices"]["mqtt-sensors"]["state"], "unknown")
        self.assertEqual(j["buffer"], {"queued": 2, "dropped": 0})
        self.assertIsNone(j["store"])  # sin almacén (pruebas)

    async def test_trace_validation_and_audit_page(self):
        status, _, body = await self.get("/api/trace?device=modbus-plc&variable=nope")
        self.assertIn("400", status)
        status, headers, body = await self.get("/audit.html")
        self.assertIn("200", status)
        html = body.decode()
        self.assertNotIn("style=", html)
        self.assertEqual(html.count("<script"), 1)
        status, _, body = await self.get("/audit.js")
        self.assertIn("200", status)
        self.assertNotIn(b"innerHTML", body)  # todo texto del servidor va por textContent

    async def test_samples_in_the_stream_carry_the_raw_evidence(self):
        self.hub.emit(Sample("modbus-plc", "level", 63.2, Quality.GOOD, T0, raw={"p": "modbus", "hex": "0278"}))
        _, _, body = await self.get("/api/state")
        self.assertEqual(json.loads(body)["samples"][0]["raw"], {"p": "modbus", "hex": "0278"})

    async def test_history_validation_returns_400_without_touching_the_db(self):
        status, _, body = await self.get("/api/history?variable=nope")
        self.assertIn("400", status)
        self.assertIn("error", json.loads(body))

    async def test_stream_sends_snapshot_then_updates(self):
        self.hub.emit(Sample("modbus-plc", "level", 10.0, Quality.GOOD, T0))
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(b"GET /api/stream HTTP/1.1\r\nHost: x\r\n\r\n")
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        self.assertIn(b"text/event-stream", head)
        await asyncio.wait_for(reader.readuntil(b"retry: 2000\n\n"), 5)
        snap = (await asyncio.wait_for(reader.readuntil(b"\n\n"), 5)).decode()
        self.assertTrue(snap.startswith("event: snapshot"))
        self.assertEqual(json.loads(snap.split("data: ", 1)[1])["samples"][0]["value"], 10.0)
        self.assertEqual(len(self.live), 1)

        self.hub.emit(Sample("modbus-plc", "level", 11.0, Quality.GOOD, T0))
        upd = (await asyncio.wait_for(reader.readuntil(b"\n\n"), 5)).decode()
        self.assertTrue(upd.startswith("event: sample"))
        self.assertEqual(json.loads(upd.split("data: ", 1)[1])["value"], 11.0)

        writer.close()
        await asyncio.sleep(0)
        for _ in range(50):  # al cerrar el cliente, la suscripción se libera
            self.hub.emit(Sample("modbus-plc", "level", 12.0, Quality.GOOD, T0))
            await asyncio.sleep(0.05)
            if len(self.live) == 0:
                break
        self.assertEqual(len(self.live), 0)


if __name__ == "__main__":
    unittest.main()


class Shutdown(unittest.IsolatedAsyncioTestCase):
    async def test_stop_does_not_wait_for_open_streams(self):
        hub, live = Hub(config.catalog()), LiveState()
        settings = config.Settings.from_env()
        settings = type(settings)(**{**settings.__dict__, "web_host": "127.0.0.1", "web_port": 0})
        web = WebServer(hub, live, settings)
        server = await web.start()
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /api/stream HTTP/1.1\r\nHost: x\r\n\r\n")
        await writer.drain()
        await asyncio.wait_for(reader.readuntil(b"event: snapshot"), 5)
        self.assertEqual(len(live), 1)
        t0 = asyncio.get_running_loop().time()
        await asyncio.wait_for(web.stop(server), 5)
        self.assertLess(asyncio.get_running_loop().time() - t0, 2.0)  # con un cliente conectado, y sin esperar a los 3 s de tope
        await asyncio.wait_for(reader.read(-1), 2)  # el servidor cierra la conexión: la lectura llega a EOF y no se cuelga
        self.assertTrue(reader.at_eof())
        writer.close()
