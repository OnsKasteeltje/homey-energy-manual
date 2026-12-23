#!/usr/bin/env python3
"""Ask the running AI agent a fixed list of questions and check its answers.

Run it on the Pi after a change to the agent, its instructions or its model. Every
question is one paid model call, so this never runs automatically. Read-only: it only
calls the local /agent/ask endpoint and saves the answers for comparison.

  python3 tools/validation/ai_agent_answers.py            all questions
  python3 tools/validation/ai_agent_answers.py --only 4 6  a selection
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

URL = "http://127.0.0.1:3210"
RESULTS = Path.home() / "ai-agent-answers"
TODAY = "today"
MAX_WORDS = 230

# Expected facts were checked against the Pi database on 23 December 2026.
# must: every pattern occurs. never: no pattern occurs. Patterns ignore case.
CASES = [
    {"question": "Waarom stopte het laden op 8 december om 19:00?",
     "date": "2026-12-08", "must": [r"doel|15,5"], "never": [r"(?<!geen )(?<!zonder )\btekort\b"]},
    {"question": "Waarom stopte het laden op 20 december om 19:10?",
     "date": "2026-12-20", "must": [r"deadline", r"0,5"]},
    {"question": "Welke deadlines zijn op 13 december niet gehaald?",
     "date": "2026-12-13", "must": [r"17[:.]00", r"18[:.]30", r"19[:.]10"], "never": [r"17[:.]30"]},
    {"question": "Wat was op 22 december de hoogste verbruiker?",
     "date": "2026-12-22", "must": [r"tesla", r"14,6", r"quatt"]},
    {"question": "Laadde de Tesla op 22 december om 11:30?",
     "date": "2026-12-22", "must": [r"waarschijnlijk|vermoedelijk"],
     "never": [r"^\W*nee\b"]},
    {"question": "Wat was de afgelopen week de hoogste verbruiker?",
     "date": TODAY, "must": [r"kWh"]},
    {"question": "Hoe is de status van de VitaPower?",
     "date": TODAY, "must": [r"\d\s*%"]},
    {"question": "Hoeveel energie heeft de VitaPower gebruikt de afgelopen week?",
     "date": TODAY, "must": [
         r"ontla|lever|afgegev|gaf", r"opgenomen|geladen|nam|op te laden|inging",
         r"eigen verbruik|verlie"]},
    {"question": "Wat deed de VitaPower op 3 december?",
     "date": "2026-12-03", "must": [r"wissel|afwissel|herhaald|steeds"],
     "never": [r"noodstroom"]},
    {"question": "Hoeveel zonnevermogen was er op 7 december om 02:00?",
     "date": "2026-12-07", "never": [r"\b6[34]\d\s*W\b"]},
    {"question": "Hoe presteerde de Quatt op 26 november?",
     "date": "2026-11-26", "must": [r"2,3", r"normaal"]},
    {"question": "Welke dagen presteerde de Quatt de afgelopen maand slechter dan normaal?",
     "context": "Hoe presteerde de Quatt op 26 november?", "date": TODAY},
    {"question": "Hoe werkte de Quatt op 26 november samen met de cv-ketel?",
     "date": "2026-11-26", "must": [r"ketel", r"schat|ongeveer|ruw|naar verwachting"]},
    {"question": "Kunnen we PV-overschot verwachten de komende week?",
     "date": TODAY, "must": [r"^\W*waarschijnlijk"],
     "never": [r"bewolk|zonnig|regen|neerslag|motregen|opklaring"]},
    {"question": "Waarom laadt de Tesla vandaag niet op zonne-overschot?",
     "date": TODAY, "must": [r"overschot|zon"]},
]

# Internal codes and Markdown do not belong on a page that shows plain text.
ALWAYS_NEVER = {
    "interne code": r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b",
    "null": r"\bnull\b",
    "sterretjes": r"\*\*",
}


def check(case, response, today):
    """Return the problems found in one answer."""
    answer = response.get("answer") or ""
    if response.get("status") != "OK" or not answer:
        return [f"geen antwoord ({response.get('reason') or response.get('status')})"]
    problems = []
    expected = today if case["date"] == TODAY else case["date"]
    if response.get("dateLocal") != expected:
        problems.append(f"dag {response.get('dateLocal')} in plaats van {expected}")
    for pattern in case.get("must", []):
        if not re.search(pattern, answer, re.IGNORECASE):
            problems.append(f"mist: {pattern}")
    for pattern in case.get("never", []):
        found = re.search(pattern, answer, re.IGNORECASE)
        if found:
            problems.append(f"hoort er niet in: {found[0].strip()}")
    for name, pattern in ALWAYS_NEVER.items():
        found = re.search(pattern, answer)
        if found:
            problems.append(f"{name}: {found[0]}")
    words = len(answer.split())
    if words > MAX_WORDS:
        problems.append(f"lang: {words} woorden")
    return problems


def call(url, payload=None, timeout=180):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            return json.load(exc)
        except ValueError:
            return {"status": "ERROR", "reason": f"HTTP_{exc.code}"}
    except (OSError, ValueError) as exc:
        return {"status": "ERROR", "reason": type(exc).__name__}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", type=int, nargs="+", metavar="NR")
    parser.add_argument("--url", default=URL)
    parser.add_argument("--results", type=Path, default=RESULTS)
    args = parser.parse_args(argv)
    numbers = args.only or list(range(1, len(CASES) + 1))
    if not all(1 <= number <= len(CASES) for number in numbers):
        parser.error(f"kies nummers van 1 tot en met {len(CASES)}")

    health = call(args.url + "/agent/health", timeout=10)
    if health.get("status") != "READY":
        print("De agent is niet bereikbaar of niet ingesteld:", health.get("reason"))
        return 2
    earlier = sorted(args.results.glob("*.json")) if args.results.is_dir() else []
    before = {}
    if earlier:
        before = {item["question"]: item["problems"]
                  for item in json.loads(earlier[-1].read_text())["answers"]}

    now = datetime.now(ZoneInfo("Europe/Amsterdam"))
    print(f"Model {health.get('model')}, {len(numbers)} vragen\n")
    answers = []
    for number in numbers:
        case = CASES[number - 1]
        context = [{"role": "user", "content": case["context"]}] if "context" in case else []
        response = call(args.url + "/agent/ask", {
            "question": case["question"], "day": "today", "conversationContext": context})
        problems = check(case, response, now.date().isoformat())
        change = ""
        if case["question"] in before and bool(before[case["question"]]) != bool(problems):
            change = "  (was goed)" if problems else "  (was fout)"
        print(f"{number:2} {'FOUT' if problems else 'goed'}  {case['question']}{change}")
        for problem in problems:
            print(f"        {problem}")
        answers.append({
            "question": case["question"], "problems": problems,
            "dateLocal": response.get("dateLocal"), "answer": response.get("answer")})

    args.results.mkdir(parents=True, exist_ok=True)
    path = args.results / f"{now:%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(
        {"model": health.get("model"), "answers": answers}, indent=2, ensure_ascii=False))
    failed = sum(bool(item["problems"]) for item in answers)
    print(f"\n{len(answers) - failed} van {len(answers)} goed. Antwoorden: {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
