#!/usr/bin/env python3
"""The answer check must find wrong answers and accept the known good ones."""
import contextlib
import importlib.util
import io
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "tools/validation/ai_agent_answers.py"
spec = importlib.util.spec_from_file_location("ai_agent_answers", TOOL)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def problems(number, answer, day):
    return tool.check(
        tool.CASES[number - 1], {"status": "OK", "answer": answer, "dateLocal": day},
        "2026-12-23")


# Real answers of 23 December 2026: first the wrong ones, then the corrected ones.
assert problems(5, "Nee. Om 11:30 stond de Tesla gepauzeerd.", "2026-12-22")
assert problems(4, "Tesla met 6,6 kWh, daarna Quatt.", "2026-12-22") == ["mist: 14,6"]
assert problems(12, "Geen dagen.", "2026-11-26") == [
    "dag 2026-11-26 in plaats van 2026-12-23"]
assert problems(14, "Waarschijnlijk niet, het blijft bewolkt.", "2026-12-23")
assert problems(6, "Quatt 98 kWh, ALWAYS_ON_LOAD 65 kWh.", "2026-12-23") == [
    "interne code: ALWAYS_ON_LOAD"]
assert problems(6, "**Quatt** 98 kWh", "2026-12-23") == ["sterretjes: **"]
assert problems(10, "Er was 643 W.", "2026-12-07")
assert problems(3, "Om 17:00, 17:30 en 19:10.", "2026-12-13")
assert not problems(
    8, "De VitaPower leverde 4,1 kWh. Hij nam 10,9 kWh op; 6,8 kWh was eigen verbruik.",
    "2026-12-23")
assert not problems(5, "Waarschijnlijk wel, maar niet met zekerheid.", "2026-12-22")
assert not problems(4, "De Tesla: 14,6 kWh. Daarna de Quatt met 12,6 kWh.", "2026-12-22")
assert not problems(14, "Waarschijnlijk niet: december gaf 3 kWh overschot.", "2026-12-23")
assert tool.check(tool.CASES[0], {"status": "UNAVAILABLE", "reason": "X"}, "2026-12-23") == [
    "geen antwoord (X)"]


class Agent(BaseHTTPRequestHandler):
    answer = "Tesla 14,6 kWh, Quatt 12,6 kWh"

    def reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply({"status": "READY", "model": "test"})

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply({"status": "OK", "answer": Agent.answer, "dateLocal": "2026-12-22"})

    def log_message(self, *_args):
        pass


server = HTTPServer(("127.0.0.1", 0), Agent)
threading.Thread(target=server.serve_forever, daemon=True).start()
with tempfile.TemporaryDirectory() as temp:
    def run():
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tool.main([
                "--only", "4", "--url", f"http://127.0.0.1:{server.server_port}",
                "--results", temp])
        return code, out.getvalue()

    code, text = run()
    assert code == 0 and "1 van 1 goed" in text
    saved = Path(temp) / "20000101-000000.json"
    next(Path(temp).glob("2*.json")).rename(saved)
    Agent.answer = "Quatt 12,6 kWh"
    code, text = run()
    assert code == 1 and "(was goed)" in text
server.shutdown()
print("PASS: AI answer check tool")
