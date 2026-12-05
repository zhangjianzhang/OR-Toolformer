"""Build the training workbook for the 'With rejected responses' condition."""
import argparse
import hashlib
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from generate_responses import SOURCE, load_responses, payload, source_rows
from verify_calls import verify


def status(row, candidate):
    if candidate["finish_reason"] != "stop" or not candidate["answer"].strip():
        return "unresolved"
    verdict = verify(row, candidate["answer"])["status"]
    if verdict == "reject" and verify(row, row["assistant"])["status"] != "pass":
        return "unresolved"
    return verdict


def build(source, responses, output):
    if output.resolve() in {source.resolve(), responses.resolve()}:
        raise ValueError("Choose an output path separate from the inputs.")
    for package, expected in (("ortools", "9.11.4210"), ("coptpy", "8.0.6")):
        if version(package) != expected:
            raise ValueError(f"Use {package}=={expected} for solver verification.")
    records = load_responses(responses)
    counts = Counter()
    with TemporaryDirectory(dir=output.parent) as tmp:
        path = Path(tmp) / "targets.xlsx"
        book = Workbook(write_only=True)
        sheet = book.create_sheet("Sheet1")
        sheet.append(("system", "user", "assistant"))
        for index, row in source_rows(source):
            candidate = records.pop(index)
            if candidate["request_sha256"] != hashlib.sha256(payload(row)).hexdigest():
                raise ValueError(f"The candidate does not match the prompt at row {index}.")
            verdict = status(row, candidate)
            counts[verdict] += 1
            target = candidate["answer"] if verdict == "reject" else row["assistant"]
            if not target.strip() or len(target) > 32767:
                raise ValueError(f"Invalid training target at row {index}.")
            cells = [WriteOnlyCell(sheet, value=v) for v in (row["system"], row["user"], target)]
            for cell in cells:
                cell.data_type = "s"
            sheet.append(cells)
        if records:
            raise ValueError("Responses contain rows outside the source workbook.")
        book.save(path)
        path.replace(output)
    print(dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--responses", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.source, args.responses, args.output)
