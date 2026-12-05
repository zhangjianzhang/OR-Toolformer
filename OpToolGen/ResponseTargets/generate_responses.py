"""Generate one Qwen-Plus target response per problem in the verified training set."""
import argparse
import hashlib
import json
import os
import runpy
import urllib.request
from pathlib import Path

from openpyxl import load_workbook


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "Dataset" / "Merge_Chat5_for_Train.xlsx"
SOURCE_SHA256 = "9d5490968f4803cce16a458fa2f3d234b419b4eb9d22647858dbc7e9aa3c6c56"
MODEL = "qwen-plus-2025-01-25"
TOOL_DESCRIPTIONS = runpy.run_path(str(ROOT / "Tools" / "constants.py"))["TOOLS_DESCRIPTION_JSON"]
LINEAR = ("Solve IP", "Solve LP", "Solve MILP")
CANDIDATES = {
    "LP": LINEAR, "IP": LINEAR, "MILP": LINEAR,
    "TSP": ("Solve IP", "Solve TSP with Distance Matrix", "Solve TSP with Coordinates"),
    "MF": ("Solve IP", "Solve MF with Matrix", "Solve MF with List"),
}
SYSTEM = (
    "You are a mathematical modeling expert and a professor of operations research at a top university. "
    "You are very good at solving various operations research problems. When solving operations research "
    "problems, you will first conduct mathematical modeling (if necessary), and then use appropriate tools "
    "to obtain the optimal solution. Users can provide you with problem descriptions in plain text, "
    "but any problem must be solved using the correct tools. \n\n"
    "<tools>{tools}</tools>\n"
    "When you need to use a tool, please follow this format: <use_tool>tool_name(param1, param2, ...)</use_tool>\n\n"
    "Always use the data provided in the problem description to avoid fabricating any incorrect data. "
    "Remember to pass in accurate and complete parameters to the tool without omission!"
)


def source_rows(source):
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError("Expected the released Merge_Chat5_for_Train.xlsx workbook.")
    book = load_workbook(source, read_only=True, data_only=True)
    try:
        rows = book.active.values
        header = next(rows)
        for index, row in enumerate(rows, start=2):
            yield index, dict(zip(header, row))
    finally:
        book.close()


def payload(row):
    tools = [TOOL_DESCRIPTIONS[name] for name in CANDIDATES[row["type"]]]
    messages = [
        {"role": "system", "content": SYSTEM.format(tools=tools)},
        {"role": "user", "content": row["user"] + " Prohibit including JSON format content!"},
    ]
    return json.dumps({"model": MODEL, "messages": messages, "temperature": 0, "max_tokens": 8192},
                      ensure_ascii=False).encode()


def load_responses(path):
    saved = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            index = record["row"]
            if index in saved or record["model"] != MODEL:
                raise ValueError(f"Duplicate row or unexpected model at row {index}.")
            saved[index] = record
    return saved


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, *args):
        return None


def generate(source, responses, endpoint):
    client = urllib.request.build_opener(NoRedirect)
    key = os.environ["DASHSCOPE_API_KEY"]
    with responses.open("a+", encoding="utf-8") as out:
        import fcntl
        fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = load_responses(responses)
        for index, row in source_rows(source):
            body = payload(row)
            digest = hashlib.sha256(body).hexdigest()
            if index in saved:
                if saved.pop(index)["request_sha256"] != digest:
                    raise ValueError(f"Saved request differs at row {index}.")
                continue
            request = urllib.request.Request(endpoint.rstrip("/") + "/chat/completions", data=body,
                      headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            with client.open(request, timeout=270) as response:
                reply = json.load(response)
            if reply["model"] != MODEL:
                raise RuntimeError(f"Unexpected model identifier at row {index}.")
            choice = reply["choices"][0]
            record = {"row": index, "model": MODEL, "request_sha256": digest,
                      "answer": choice["message"].get("content") or "", "finish_reason": choice["finish_reason"]}
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
        if saved:
            raise ValueError("Saved responses contain rows outside the source workbook.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--responses", type=Path, required=True, help="JSONL file for new or resumed generation")
    parser.add_argument("--base-url", required=True, help="Your provider's Beijing OpenAI-compatible HTTPS base URL")
    args = parser.parse_args()
    if not args.base_url.startswith("https://"):
        parser.error("The base URL must use HTTPS.")
    generate(args.source, args.responses, args.base_url)
