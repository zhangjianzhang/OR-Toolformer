"""Read-only verification against an accepted workbook row. No model text is executed."""
import ast
import itertools
import math
import re
import runpy
import tempfile
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FLOW_FILE = ROOT / "Tools" / "MF.py"
UTIL = runpy.run_path(str(ROOT / "utils.py"))
LP_FIELDS = ("goal", "objective_function", "constraints", "variable_bounds")
FIELDS = {
    "Solve LP": LP_FIELDS,
    "Solve IP": LP_FIELDS + ("variable_binaries",),
    "Solve MILP": LP_FIELDS + ("variable_binaries", "variable_integers"),
    "Solve MF with Matrix": ("matrix",),
    "Solve MF with List": ("start_nodes", "end_nodes", "capacities"),
    "Solve TSP with Coordinates": ("num_nodes", "coordinates", "distance_method"),
    "Solve TSP with Distance Matrix": ("num_nodes", "matrix_type", "matrix_data"),
}


def result(status, reason, **details):
    return {"status": status, "reason": reason, **details}


def arguments(tool, text):
    # Preserve the original graph generators' extra double-quoted wrapper. Broken
    # quoting raised an exception there and skipped the sample without a verdict.
    if tool.startswith(("Solve TSP", "Solve MF")):
        text = ast.literal_eval('"' + text + '"')
    call = ast.parse("f(" + text + ")", mode="eval").body
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != "f":
        raise ValueError("invalid call")
    fields = FIELDS[tool]
    if len(call.args) > len(fields):
        raise ValueError("excess positional arguments")
    values = {name: ast.literal_eval(arg) for name, arg in zip(fields, call.args)}
    for keyword in call.keywords:
        if keyword.arg not in fields or keyword.arg in values:
            raise ValueError("unknown or duplicate argument")
        values[keyword.arg] = ast.literal_eval(keyword.value)
    if tool == "Solve TSP with Coordinates":
        values.setdefault("distance_method", "EUC_2D")
    return [values[name] for name in fields]


def lp_text(tool, args):
    goal, objective, constraints, bounds, *domains = args
    if goal not in ("Maximize", "Minimize") or not all(isinstance(x, list) for x in [constraints, bounds, *domains]):
        raise ValueError("invalid LP arguments")
    lines = [goal, objective, "Subject To", *constraints, "Bounds", *bounds]
    binary = domains[0] if domains else []
    integers = domains[1] if len(domains) == 2 else []
    if tool == "Solve IP":
        integers = [name for name in re.findall(r"\b(x\d+)", objective) if name not in binary]
    for header, names in [("Binaries", binary), ("Integers", integers)]:
        if names:
            lines.extend([header, *names])
    return "\n".join([*lines, "End"])


@lru_cache(maxsize=1)
def copt_env():
    import coptpy
    return coptpy.Envr()


def solve_copt(lp, folder):
    from coptpy import COPT
    model = copt_env().createModel()
    model.setParam("Logging", 0)
    model.setParam("TimeLimit", 10)
    path = Path(folder) / "problem.lp"
    path.write_text(lp, encoding="utf-8")
    model.read(str(path))
    model.solve()
    if model.status in (COPT.INFEASIBLE, COPT.UNBOUNDED, COPT.INF_OR_UNB):
        return None, model.status
    if model.status != COPT.OPTIMAL:
        raise RuntimeError(f"COPT status {model.status}")
    solution = path.with_suffix(".sol")
    model.write(str(solution))
    lines = solution.read_text().splitlines()
    return [lines[0].split()[-1], dict(line.split() for line in lines[1:] if line.strip())], model.status


def audit_copt(tool, reference, predicted, gold):
    # The NEOS wrapper compared both .sol fields as strings. Local COPT may
    # print different final digits or pick a different optimal solution.
    with tempfile.TemporaryDirectory() as folder:
        ref_out, _ = solve_copt(lp_text(tool, reference), folder)
        out, status = solve_copt(lp_text(tool, predicted), folder)
    details = {"backend": f"COPT {version('coptpy')}", "reference_objective": gold[0]}
    if ref_out is None or not math.isclose(float(ref_out[0]), float(gold[0]), rel_tol=1e-7, abs_tol=1e-8):
        return result("unresolved", "reference_not_reproduced", **details)
    if out is None:
        return result("reject", "infeasible_or_unbounded", solver_status=status, **details)
    details["predicted_objective"] = out[0]
    if out == gold:
        return result("pass", "exact_solver_fields", **details)
    if not math.isclose(float(out[0]), float(gold[0]), rel_tol=1e-7, abs_tol=1e-8):
        return result("reject", "objective_mismatch", **details)
    if ref_out == gold and set(out[1]) != set(gold[1]):
        return result("reject", "solution_variable_names_mismatch", **details)
    return result("unresolved", "close_objective_or_alternative_solution", **details)


@lru_cache(maxsize=1)
def maximum_flow_module():
    if version("ortools") != "9.11.4210":
        raise RuntimeError("maximum flow requires project ortools==9.11.4210")
    return runpy.run_path(str(FLOW_FILE))


def audit_flow(tool, args, gold):
    functions = maximum_flow_module()
    if tool == "Solve MF with Matrix":
        matrix, = args
        if len(matrix) > 500 or any(len(row) != len(matrix) for row in matrix):
            raise ValueError("unsupported capacity matrix")
        capacities = [v for row in matrix for v in row]
    else:
        tails, heads, capacities = args
        if not tails or not (len(tails) == len(heads) == len(capacities)):
            raise ValueError("invalid arc arrays")
        if any(type(n) != int or not 0 <= n < 10000 for n in [*heads, *tails]):
            raise ValueError("unsupported node index")
        if min(tails) == max(heads):
            raise ValueError("source equals sink")
    if any(type(v) not in (int, float) or not 0 <= v < 2**60 or int(v) != v for v in capacities):
        raise ValueError("unsupported capacity")
    if tool == "Solve MF with Matrix":
        arcs = [(i,j) for i,row in enumerate(matrix) for j,v in enumerate(row) if v]
        if not arcs or min(i for i,_ in arcs) == max(j for _,j in arcs):
            raise ValueError("missing or identical terminals")
        out = functions["solve_mf_with_matrix"](matrix)
    else:
        out = functions["solve_mf_with_list"](*args)
    if out[0] is None:
        return result("unresolved", "flow_solver_no_optimum")
    details = {"backend": "OR-Tools 9.11.4210", "reference_objective": gold[0], "predicted_objective": out[0]}
    if out == gold:
        return result("pass", "exact_solver_fields", **details)
    if out[0] != gold[0]:
        return result("reject", "objective_mismatch", **details)
    # All optimal flows must reproduce the input arc order, endpoints and capacities.
    if [(a,b,c) for a,b,_,c in out[1]] != [(a,b,c) for a,b,_,c in gold[1]]:
        return result("reject", "reference_arc_metadata_impossible", **details)
    return result("unresolved", "alternative_maximum_flow", **details)


def tsp_weights(tool, args):
    n = args[0]
    if type(n) != int or not 2 <= n <= 9:
        raise ValueError("outside small-tour exact check")
    if tool == "Solve TSP with Coordinates":
        _, coordinates, metric = args
        if [int(k) for k in coordinates] != list(range(1, n + 1)):
            raise ValueError("unconfirmed TSPLIB node numbering")
        points = list(coordinates.values())
        if metric == "GEO":
            # Concorde UTIL/edgelen.c uses truncated degrees and this PI value.
            def radians(v):
                return 3.141592 * (int(v) + (v - int(v)) * 5 / 3) / 180
            coords = [(radians(a), radians(b)) for a, b in points]
            def geo(a, b, c, d):
                longitude = math.cos(b - d)
                q = ((1 + longitude) * math.cos(a - c) - (1 - longitude) * math.cos(a + c)) / 2
                return int(6378.388 * math.acos(max(-1, min(1, q))) + 1)
            return [[geo(*a, *b) for b in coords] for a in coords]
        metrics = {"EUC_2D": math.hypot, "MAN_2D": lambda x, y: abs(x) + abs(y),
                   "MAX_2D": lambda x, y: max(abs(x), abs(y))}
        return [[int(metrics[metric](x1 - x2, y1 - y2) + 0.5) for x2, y2 in points] for x1, y1 in points]
    _, kind, matrix = args
    if kind == "FULL_MATRIX":
        weights = matrix
    elif kind == "LOWER_DIAG_ROW":
        weights = [[matrix[max(i, j)][min(i, j)] for j in range(n)] for i in range(n)]
    elif kind == "UPPER_DIAG_ROW":
        weights = [[matrix[min(i, j)][abs(i - j)] for j in range(n)] for i in range(n)]
    else:
        raise ValueError("unknown matrix format")
    if kind == "LOWER_DIAG_ROW" and list(map(len, matrix)) != list(range(1, n + 1)):
        raise ValueError("invalid triangular matrix")
    if kind == "UPPER_DIAG_ROW" and list(map(len, matrix)) != list(range(n, 0, -1)):
        raise ValueError("invalid triangular matrix")
    if len(weights) != n or any(len(row) != n for row in weights):
        raise ValueError("invalid matrix dimensions")
    if any(type(x) != int or x < 0 or x != weights[j][i] for i,row in enumerate(weights) for j,x in enumerate(row)):
        raise ValueError("unsupported explicit edge weights")
    return weights


def audit_tsp(tool, args, gold):
    w = tsp_weights(tool, args)
    n = len(w)
    distance = min(sum(w[a][b] for a, b in zip((0, *route), (*route, 0)))
                   for route in itertools.permutations(range(1, n)))
    details = {"backend": "exact tour enumeration", "reference_objective": gold[0], "predicted_objective": distance}
    if distance != float(gold[0]):
        return result("reject", "objective_mismatch", **details)
    if any(not (1 <= a <= n and 1 <= b <= n and w[a-1][b-1] == cost) for a,b,cost in gold[1]):
        return result("reject", "reference_tour_edges_impossible", **details)
    # Matching tour length cannot recover Concorde's chosen ordering.
    return result("unresolved", "concorde_tour_order_unconfirmed", **details)


def verify(row, answer):
    """Return a pass, definite rejection, or unresolved verdict. API errors stay upstream."""
    if not isinstance(answer, str) or not answer.strip():
        return result("unresolved", "empty_response")
    tool = row["tool"]
    predicted = UTIL["extract_tool_name"](answer)
    if predicted != tool:
        return result("reject", "tool_name_mismatch", expected_tool=tool, predicted_tool=predicted[:120])
    try:
        args = arguments(tool, UTIL["extract_tool_input"](answer))
    except (ValueError, SyntaxError, TypeError, KeyError, RecursionError) as exc:
        return result("unresolved", "legacy_parser_exception_or_nonliteral", detail=type(exc).__name__)
    ref_args = ast.literal_eval(row["input"])
    if len(args) != len(ref_args):
        return result("reject", "argument_count_mismatch")
    if args == ref_args:
        return result("pass", "exact_reference_arguments")
    if tool == "Solve TSP with Coordinates" and args[0] == ref_args[0] and args[2] == ref_args[2]:
        # TSP._generate_tsplib_format writes the node, x and y verbatim. A str
        # key or a list of coordinates can serialize identically to int/tuple.
        def node_lines(coords):
            return [(str(node), str(x), str(y)) for node, (x, y) in coords.items()]
        try:
            if node_lines(args[1]) == node_lines(ref_args[1]):
                return result("pass", "identical_tsplib_solver_input")
        except (AttributeError, TypeError, ValueError):
            pass
    # Workbook also retains the accepted model call. Identical parsed inputs can
    # reuse its observed judge=True, including cases with alternate LP spellings.
    if str(row.get("judge")).lower() == "true" and row.get("pred_input"):
        try:
            if args == arguments(tool, row["pred_input"]):
                return result("pass", "cached_verified_arguments")
        except (ValueError, SyntaxError, TypeError, KeyError, RecursionError):
            pass
    gold = ast.literal_eval(row["output"])
    try:
        if tool.startswith("Solve MF"):
            return audit_flow(tool, args, gold)
        if tool.startswith("Solve TSP"):
            return audit_tsp(tool, args, gold)
        return audit_copt(tool, ref_args, args, gold)
    except Exception as exc:
        # Includes missing dependencies, license/size limits, unsupported syntax
        # and native solver failures. These records never become training negatives.
        return result("unresolved", "solver_or_input_not_verified", detail=f"{type(exc).__name__}: {exc}"[:260])
