"""Generate structured solver calls for the four benchmarks in Table 9."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

BASE = "unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit"
REVISION = "f15c379fb32bb402fa06a7ae9aecb1febf4b79ec"
MAX_LENGTH = 5120
TOKENIZER = Path(__file__).resolve().parents[1] / "Unsloth-SFT-Llama-3.1-8B-Instruct-Lora"
SOURCES = {
    "NL4Opt": ("NL4OPT_with_optimal_solution.json", 245),
    "MAMO-EasyLP": ("MAMO_EasyLP.json", 652),
    "MAMO-ComplexLP": ("MAMO_ComplexLP.json", 211),
    "IndustryOR": ("IndustryOR.json", 100),
}
BENCHMARK_SHA256 = "e0a66ff7d0c26305adc94ad071d70d64497265941289f682adccf7ba09a726d5"

TOOLS = [{'name': 'Solve IP',
  'description': 'useful when you need to solve an Integer Programming (IP: all decision variables are '
                 'required to take integer values, and both the objective function and constraints are '
                 'linear.) problem defined by an objective function, constraints, variable bounds, and '
                 'binary variables.',
  'parameters': {'type': 'object',
                 'properties': {'goal': {'type': 'string',
                                         'description': 'the goal of the IP, which can be either '
                                                        "'Maximize' or 'Minimize'.",
                                         'enum': ['Maximize', 'Minimize']},
                                'objective_function': {'type': 'string',
                                                       'description': 'the objective function '
                                                                      'expressed in lp file format '
                                                                      "(e.g., 'obj: 8 x1 + 2 x2 + 3 "
                                                                      "x3')."},
                                'constraints': {'type': 'array',
                                                'description': 'a list of constraints expressed in lp '
                                                               "file format (e.g., ['c1: 4 x1 + 3 x2 "
                                                               "<= 28', 'c2: 3 x1 + 2 x2 <= 19', 'c3: "
                                                               "x2 + 3 x3 <= 14']).",
                                                'items': {'type': 'string'}},
                                'variable_bounds': {'type': 'array',
                                                    'description': 'a list of variable bounds '
                                                                   'expressed in lp file format (e.g., '
                                                                   "['x1 >= 0', 'x2 >= 0']).",
                                                    'items': {'type': 'string'}},
                                'variable_binaries': {'type': 'array',
                                                      'description': 'a list of binary variables '
                                                                     "(e.g., ['x3']).",
                                                      'items': {'type': 'string'}}},
                 'required': ['goal',
                              'objective_function',
                              'constraints',
                              'variable_bounds',
                              'variable_binaries']}},
 {'name': 'Solve LP',
  'description': 'useful when you need to solve a Linear Programming (LP: find the best outcome in a '
                 'model with linear relationships, subject to a set of constraints.) problem defined '
                 'by an objective function, constraints, and variable bounds.',
  'parameters': {'type': 'object',
                 'properties': {'goal': {'type': 'string',
                                         'description': 'the goal of the LP, which can be either '
                                                        "'Maximize' or 'Minimize'.",
                                         'enum': ['Maximize', 'Minimize']},
                                'objective_function': {'type': 'string',
                                                       'description': 'the objective function '
                                                                      'expressed in lp file format '
                                                                      "(e.g., 'obj: 8 x + 15 y')."},
                                'constraints': {'type': 'array',
                                                'description': 'a list of constraints expressed in lp '
                                                               "file format (e.g., ['c1: 10 x + 15 y "
                                                               "<= 3000', 'c2: x + y <= 250']).",
                                                'items': {'type': 'string'}},
                                'variable_bounds': {'type': 'array',
                                                    'description': 'a list of variable bounds '
                                                                   'expressed in lp file format (e.g., '
                                                                   "['x >= 0', 'y >= 0']).",
                                                    'items': {'type': 'string'}}},
                 'required': ['goal', 'objective_function', 'constraints', 'variable_bounds']}},
 {'name': 'Solve MILP',
  'description': 'useful when you need to solve a Mixed Integer Linear Programming (MILP: the '
                 'objective function and constraints are linear, but some of the decision variables '
                 'are restricted to integer values, while others can be continuous.) problem defined '
                 'by an objective function, constraints, variable bounds, binary variables, and '
                 'integer variables.',
  'parameters': {'type': 'object',
                 'properties': {'goal': {'type': 'string',
                                         'description': 'the goal of the MILP, which can be either '
                                                        "'Maximize' or 'Minimize'.",
                                         'enum': ['Maximize', 'Minimize']},
                                'objective_function': {'type': 'string',
                                                       'description': 'the objective function '
                                                                      'expressed in lp file format '
                                                                      "(e.g., 'obj: 3 x1 + 5 x2 + x3 + "
                                                                      "x4')."},
                                'constraints': {'type': 'array',
                                                'description': 'a list of constraints expressed in lp '
                                                               "file format (e.g., ['c1: 2 x1 + x2 + "
                                                               "x4 <= 18.5', 'c2: x1 + 2 x2 <= 15', "
                                                               "'c3: x2 + x3 <= 8.5']).",
                                                'items': {'type': 'string'}},
                                'variable_bounds': {'type': 'array',
                                                    'description': 'a list of variable bounds '
                                                                   'expressed in lp file format (e.g., '
                                                                   "['x1 >= 0', 'x2 >= 0', 'x3 >= "
                                                                   "0']).",
                                                    'items': {'type': 'string'}},
                                'variable_binaries': {'type': 'array',
                                                      'description': 'a list of binary variables '
                                                                     "(e.g., ['x4']).",
                                                      'items': {'type': 'string'}},
                                'variable_integers': {'type': 'array',
                                                      'description': 'a list of integer variables '
                                                                     "(e.g., ['x1', 'x2']).",
                                                      'items': {'type': 'string'}}},
                 'required': ['goal',
                              'objective_function',
                              'constraints',
                              'variable_bounds',
                              'variable_binaries',
                              'variable_integers']}}]
SYSTEM = (
    'You are a mathematical modeling expert and a professor of operations research at a top '
    'university. You are very good at solving various operations research problems. When '
    'solving operations research problems, you will first conduct mathematical modeling (if '
    'necessary), and then use appropriate tools to obtain the optimal solution. Users can '
    'provide you with problem descriptions in plain text, but any problem must be solved using '
    'the correct tools. \n\n<tools>'
    + str(TOOLS) +
    '</tools>\n\nWhen you need to use a tool, please follow this format: '
    '<use_tool>tool_name(param1, param2, ...)</use_tool>\n\nAlways use the data provided in the '
    'problem description to avoid fabricating any incorrect data. Remember to pass in accurate '
    'and complete parameters to the tool without omission!'
)
SUFFIX = '\n\nYou need to use a suitable tool to solve this problem, rather than solving it directly. Let’s think step by step.'
TEMPLATE_DATE = 'Cutting Knowledge Date: December 2023\nToday Date: 26 Jul 2024\n\n'


def load_benchmarks(directory):
    rows = []
    for name, (filename, expected) in SOURCES.items():
        text = (directory / filename).read_text(encoding="utf-8")
        records = (json.loads(text) if text.lstrip().startswith("[") else
                   [json.loads(line) for line in text.splitlines() if line.strip()])
        if len(records) != expected:
            raise ValueError(f"{filename}: expected {expected} problems, found {len(records)}")
        for index, record in enumerate(records, 1):
            rows.append({"id": f"{name}/{index}", "dataset": name,
                         "question": record["en_question"], "reference": record["en_answer"]})
    # Hash only the ordered evaluation fields, so JSON formatting does not affect the check.
    encoded = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    if hashlib.sha256(encoded.encode()).hexdigest() != BENCHMARK_SHA256:
        raise ValueError("Benchmark questions, answers or order differ from the snapshot in README.md")
    return rows


def render(tokenizer, question):
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": question.strip() + SUFFIX}]
    text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    return text.replace(TEMPLATE_DATE, "")


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", type=Path, help="Directory containing the four source JSON files")
    parser.add_argument("predictions", type=Path, help="Output SQLite file for one model condition")
    parser.add_argument("--adapter", type=Path, help="LoRA adapter directory; omit for the untuned model")
    parser.add_argument("--model-snapshot", type=Path, help="Local copy of the four-bit base revision")
    parser.add_argument("--tokenizer", type=Path, default=TOKENIZER)
    args = parser.parse_args()
    rows = load_benchmarks(args.datasets)

    from unsloth import FastLanguageModel
    import bitsandbytes as bnb
    from huggingface_hub import snapshot_download
    from peft import PeftModel
    import torch
    from transformers import AutoTokenizer

    model_dir = args.model_snapshot or Path(snapshot_download(BASE, revision=REVISION))
    if file_hash(model_dir / "model.safetensors") != "f6c8ab7a8b2790ce56f3ae3946ad39866fc5250b51b277c9d0eee83ac4f26a92":
        raise ValueError("The local four-bit weights differ from the specified base revision")
    model, _ = FastLanguageModel.from_pretrained(
        model_name=str(model_dir.resolve()), max_seq_length=MAX_LENGTH,
        load_in_4bit=True, dtype=torch.float16, device_map={"": 0}, local_files_only=True)
    for layer in model.modules():
        if isinstance(layer, bnb.nn.Linear4bit):
            layer.compute_dtype = torch.float16
            if layer.weight.quant_state.dtype != torch.float16:
                raise ValueError("Expected FP16 dequantization")
    if args.adapter:
        model = PeftModel.from_pretrained(model, str(args.adapter), is_trainable=False)
    FastLanguageModel.for_inference(model)
    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer, local_files_only=True)

    metadata = json.dumps({
        "base": BASE, "base_revision": REVISION, "benchmarks": BENCHMARK_SHA256,
        "script": file_hash(Path(__file__)),
        "tokenizer": {f: file_hash(args.tokenizer / f) for f in
                      ("tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")},
        "adapter": file_hash(args.adapter / "adapter_model.safetensors") if args.adapter else None,
        "adapter_config": file_hash(args.adapter / "adapter_config.json") if args.adapter else None,
    }, sort_keys=True)
    with closing(sqlite3.connect(args.predictions)) as db:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY, meta TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS predictions "
                       "(id TEXT PRIMARY KEY, text TEXT, input_tokens INT, generated_tokens INT)")
            db.execute("INSERT OR IGNORE INTO run VALUES (1, ?)", (metadata,))
            if db.execute("SELECT meta FROM run WHERE id=1").fetchone()[0] != metadata:
                raise ValueError("Existing predictions belong to a different run; use another output file")
        done = {key for key, in db.execute("SELECT id FROM predictions")}
        with torch.inference_mode():
            for row in rows:
                if row["id"] in done:
                    continue
                inputs = tokenizer([render(tokenizer, row["question"])], return_tensors="pt").to("cuda")
                sequence = model.generate(**inputs, max_new_tokens=MAX_LENGTH, use_cache=True,
                                          do_sample=False, top_p=0.95)
                text = tokenizer.batch_decode(sequence)[0].split("assistant")[-1]
                n = inputs.input_ids.shape[1]
                with db:
                    db.execute("INSERT INTO predictions VALUES(?,?,?,?)",
                               (row["id"], text, n, sequence.shape[1] - n))
                print(row["id"], flush=True)


if __name__ == "__main__":
    main()
