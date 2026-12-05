"""Score benchmark predictions by executing their generated calls with COPT."""

import argparse
import ast
import inspect
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from fractions import Fraction
from pathlib import Path

from predict_benchmarks import BENCHMARK_SHA256, SOURCES, load_benchmarks

def parse_model(text):
    """Extract the solver call and serialize its arguments as an LP model."""
    def decimal(match):
        try:
            return str(float(Fraction(match[1])))
        except ZeroDivisionError:
            return "0"

    text = re.sub(r"\(?(\b\d+/\d+\b)\)?", decimal, text)
    name = re.search(r"<use_tool>(.*?)\(", text, re.S)
    args = re.search(r"<use_tool>.*\((.*?)\)</use_tool>", text, re.S)
    if not name or not args:
        raise ValueError("unparseable_call")
    tool = name[1].strip()
    fields = ["goal", "objective_function", "constraints", "variable_bounds"]
    if tool not in {"Solve LP", "Solve IP", "Solve MILP"}:
        raise ValueError("off_menu")
    if tool != "Solve LP":
        fields.append("variable_binaries")
    if tool == "Solve MILP":
        fields.append("variable_integers")
    call = ast.parse("f(" + args[1].strip() + ")", mode="eval").body
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != "f":
        raise ValueError("invalid_call")
    keywords = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
    if None in keywords or len(keywords) != len(call.keywords):
        raise ValueError("invalid_keyword")
    sig = inspect.Signature([inspect.Parameter(f, inspect.Parameter.POSITIONAL_OR_KEYWORD) for f in fields])
    x = sig.bind(*(ast.literal_eval(a) for a in call.args), **keywords).arguments
    if x["goal"] not in ("Maximize", "Minimize") or not isinstance(x["objective_function"], str):
        raise ValueError("invalid_goal_or_objective")
    for f in fields[2:]:
        if not isinstance(x[f], list) or not all(isinstance(s, str) for s in x[f]):
            raise ValueError("invalid_argument_list")
    lines = [x["goal"], x["objective_function"], "Subject To", *x["constraints"], "Bounds", *x["variable_bounds"]]
    binaries = x.get("variable_binaries", [])
    integers = x.get("variable_integers", [])
    if tool == "Solve IP":
        integers = [v for v in re.findall(r"\b(x\d+)", x["objective_function"]) if v not in binaries]
    for section, names in [("Binaries", binaries), ("Integers", integers)]:
        if names:
            lines.extend([section, *names])
    return tool, "\n".join([*lines, "End"])


def local_result(env, lp):
    import coptpy as cp
    model = env.createModel()
    model.setParam("Logging", 0)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "input.lp"
        path.write_text(lp)
        try:
            model.read(str(path))
        except cp.CoptError as e:
            if getattr(e, "retcode", None) == 3 and "failed to read lp file" in str(e).lower():
                return "invalid_model", None
            raise
        model.solve()
    if model.status == cp.COPT.OPTIMAL:
        return "optimal", float(model.objval)
    if model.status in (cp.COPT.INFEASIBLE, cp.COPT.UNBOUNDED, cp.COPT.INF_OR_UNB):
        return "no_optimum", None
    raise RuntimeError(f"incomplete solver status {model.status}")


def numeric_match(reference, status, objective):
    if status != "optimal" or reference == "No Best Solution":
        return False
    return abs(round(float(reference), 2) - round(objective, 2)) <= 0.05


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", type=Path, help="Directory containing the four benchmark JSON files")
    parser.add_argument("predictions", type=Path, help="SQLite file produced by predict_benchmarks.py")
    parser.add_argument("--diagnose-easylp", action="store_true",
                        help="Re-solve EasyLP no-optimum models after changing binary declarations to integers")
    args = parser.parse_args()
    rows = load_benchmarks(args.datasets)
    import json
    import coptpy

    with closing(sqlite3.connect(args.predictions.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        meta = json.loads(db.execute("SELECT meta FROM run WHERE id=1").fetchone()[0])
        predictions = dict(db.execute("SELECT id, text FROM predictions"))
    if meta["benchmarks"] != BENCHMARK_SHA256 or set(predictions) != {row["id"] for row in rows}:
        raise ValueError("Scoring requires predictions for all 1,208 benchmark inputs")
    env = coptpy.Envr()
    correct = Counter()
    no_optimum = binary = recovered = 0
    for row in rows:
        try:
            _, lp = parse_model(predictions[row["id"]])
        except (SyntaxError, ValueError, TypeError, RecursionError):
            continue
        status, value = local_result(env, lp)
        correct[row["dataset"]] += numeric_match(row["reference"], status, value)

        if args.diagnose_easylp and row["dataset"] == "MAMO-EasyLP" and status == "no_optimum":
            no_optimum += 1
            if "\nBinaries\n" in lp:
                binary += 1
                body, declarations = lp.split("\nBinaries\n")
                names = declarations.removesuffix("\nEnd").replace("\nIntegers\n", "\n")
                new_status, new_value = local_result(env, body + "\nIntegers\n" + names + "\nEnd")
                recovered += numeric_match(row["reference"], new_status, new_value)

    for dataset, (_, n) in SOURCES.items():
        print(f"{dataset}: {correct[dataset]}/{n} ({100 * correct[dataset] / n:.1f}%)")
    if args.diagnose_easylp:
        print(f"EasyLP diagnostic: {no_optimum} with no optimum, {binary} with binary variables, "
              f"{recovered} reference objectives recovered")


if __name__ == "__main__":
    main()
