"""Train the Llama-3.1-8B-Instruct adapter with rejected responses on three GPUs."""
import argparse
import contextlib
import fcntl
import hashlib
import importlib.metadata
import json
import math
import os
import random
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path


SEED = 3407
WEIGHTS_SHA256 = "f6c8ab7a8b2790ce56f3ae3946ad39866fc5250b51b277c9d0eee83ac4f26a92"
LENGTH = 5120
FIELDS = ("system", "user", "assistant")
TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]
BASE_MODEL = "unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit"
BASE_REVISION = "f15c379fb32bb402fa06a7ae9aecb1febf4b79ec"


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def read_rows(path):
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            records = iter(book.active.values)
            columns = next(records)
            indices = [columns.index(k) for k in FIELDS]
            rows = [dict(zip(FIELDS, [row[i] for i in indices])) for row in records]
        finally:
            book.close()
    elif path.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    else:
        raise ValueError("Expected a training .xlsx or .jsonl")
    for i, row in enumerate(rows, 1):
        if any(not isinstance(row.get(k), str) or not row[k].strip() for k in FIELDS):
            raise ValueError(f"Missing or empty training text at row {i}")
    return rows


def render(tokenizer, row):
    cleaned = "\n".join(line.replace("**", "").strip("*- ").strip() for line in row["assistant"].split("\n"))
    messages = [{"role": key, "content": row[key] if key != "assistant" else cleaned} for key in FIELDS]
    text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=False)
    return text.replace("Cutting Knowledge Date: December 2023\nToday Date: 26 Jul 2024\n\n", "")


def epoch_groups(size, epoch):
    import torch
    order = torch.randperm(size, generator=torch.Generator().manual_seed(SEED + epoch)).tolist()
    return [order[start:start + 64] for start in range(0, size, 64)]


def local_rows(group, rank):
    return group[rank::3]


def encode(tokenizer, rows):
    import torch
    result = []
    for start in range(0, len(rows), 128):
        texts = [render(tokenizer, row) for row in rows[start:start + 128]]
        batch = tokenizer(texts, add_special_tokens=False, truncation=True, max_length=LENGTH,
                          return_attention_mask=False)["input_ids"]
        for ids in batch:
            if len(ids) < 2 or ids[0] != tokenizer.bos_token_id or ids[1] == tokenizer.bos_token_id:
                raise ValueError("Unexpected training sequence or BOS markers")
            result.append(torch.tensor(ids, dtype=torch.int32))
    return result


def collate(sequences, pad_id, device):
    import torch
    length = 8 * math.ceil(max(map(len, sequences)) / 8)
    ids = torch.full((len(sequences), length), pad_id, dtype=torch.long)
    mask = torch.zeros_like(ids)
    labels = torch.full_like(ids, -100)
    for index, seq in enumerate(sequences):
        ids[index, :len(seq)] = labels[index, :len(seq)] = seq
        mask[index, :len(seq)] = 1
    return dict(input_ids=ids.to(device), attention_mask=mask.to(device), labels=labels.to(device))


def exchange(params, gradients):
    """Sum scaled gradients on rank 0, or distribute the authoritative new weights."""
    import torch
    import torch.distributed as dist
    tensors = [p.grad if gradients else p.data for p in params]
    if any(t is None or t.dtype != torch.float32 for t in tensors):
        raise RuntimeError("Missing gradient or unexpected trainable precision")
    flat = torch.cat([t.reshape(-1) for t in tensors])
    if gradients:
        dist.reduce(flat, dst=0, op=dist.ReduceOp.SUM)
        if dist.get_rank() != 0:
            return
    else:
        dist.broadcast(flat, src=0)
    offset = 0
    for t in tensors:
        t.copy_(flat.narrow(0, offset, t.numel()).view_as(t))
        offset += t.numel()


def gather(value):
    import torch.distributed as dist
    gathered = [None] * dist.get_world_size()
    dist.all_gather_object(gathered, value)
    return gathered


def rng_state(value=None):
    import numpy as np
    import torch
    if value is None:
        return (random.getstate(), np.random.get_state(), torch.get_rng_state(), torch.cuda.get_rng_state())
    py, numpy, cpu, cuda = value
    random.setstate(py)
    np.random.set_state(numpy)
    torch.set_rng_state(cpu)
    torch.cuda.set_rng_state(cuda)


def probe(tensor):
    return hashlib.sha256(tensor.detach().contiguous().cpu().numpy().tobytes()).hexdigest()


def load_replica(model_dir):
    # Initialize Unsloth on the single device visible to this process.
    from unsloth import FastLanguageModel
    import bitsandbytes as bnb
    import torch
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(model_dir), max_seq_length=LENGTH, load_in_4bit=True,
        dtype=torch.float16, device_map={"": 0}, local_files_only=True, use_exact_model_name=True)
    quantized = [m for m in model.modules() if isinstance(m, bnb.nn.Linear4bit)]
    if not quantized or model.get_input_embeddings().weight.dtype != torch.float16:
        raise ValueError("Expected the frozen 4-bit model with FP16 embeddings")
    for m in quantized:
        m.compute_dtype = torch.float16
        if m.weight.quant_state.dtype != torch.float16:
            raise ValueError("Unexpected 4-bit dequantization precision")
    model = FastLanguageModel.get_peft_model(
        model, r=16, lora_alpha=16, lora_dropout=0, target_modules=TARGETS, bias="none",
        use_gradient_checkpointing="unsloth", random_state=SEED, use_rslora=False)
    FastLanguageModel.for_training(model)
    model.config.use_cache = False
    tokenizer.padding_side = "right"
    params = []
    for name, param in model.named_parameters():
        if param.requires_grad:
            if "lora_" not in name:
                raise RuntimeError(f"Unexpected trainable parameter {name}")
            param.data = param.data.float()
            params.append(param)
    watched = next(p for name, p in model.named_parameters() if ".lora_B." in name)
    return model, tokenizer, params, watched


def checkpoints(output):
    return sorted(output.glob("checkpoint-[0-9]*"), key=lambda p: int(p.name.partition("-")[2]))


def write_checkpoint(output, model, optimizer, scheduler, scaler, states, evidence):
    import torch
    stage = Path(tempfile.mkdtemp(prefix=".saving-", dir=output))
    model.save_pretrained(stage, save_embedding_layers=False)
    torch.save(dict(optimizer=optimizer.state_dict(), scheduler=scheduler.state_dict(),
                    scaler=scaler.state_dict(), rng=states), stage / "training.pt")
    save(stage / "progress.json", evidence)
    stage.rename(output / f"checkpoint-{evidence['global_step']}")
    for old in checkpoints(output)[:-2]:
        shutil.rmtree(old)


def publish(output, tokenizer, config, proof):
    checkpoint = output / f"checkpoint-{proof['global_step']}"
    final = output / "lora_model"
    if not final.is_dir():
        stage = Path(tempfile.mkdtemp(prefix=".exporting-", dir=output))
        for name in ("adapter_config.json", "adapter_model.safetensors"):
            shutil.copyfile(checkpoint / name, stage / name)
        adapter_config = stage / "adapter_config.json"
        metadata = json.loads(adapter_config.read_text())
        metadata.update(base_model_name_or_path=BASE_MODEL, revision=BASE_REVISION)
        save(adapter_config, metadata)
        tokenizer.save_pretrained(stage)
        stage.rename(final)
    digest = sha(final / "adapter_model.safetensors")
    if digest != sha(checkpoint / "adapter_model.safetensors"):
        raise RuntimeError("Final adapter differs from the last complete checkpoint")
    save(output / "completed.json", {**config, **proof, "adapter_sha256": digest, "status": "complete"})
    print("TRAIN_COMPLETE", final, flush=True)


def run(a, rank, config, model, tok, params, watched):
    import bitsandbytes as bnb
    import torch
    import torch.distributed as dist
    from peft import set_peft_model_state_dict
    from safetensors.torch import load_file
    from transformers import get_linear_schedule_with_warmup

    root = rank == 0
    device = torch.device("cuda", 0)
    if root:
        manifest = a.output / "training-config.json"
        if manifest.exists():
            if json.loads(manifest.read_text()) != config:
                raise RuntimeError("Existing run uses different inputs or settings")
        elif any(p.name != ".train.lock" for p in a.output.iterdir()):
            raise RuntimeError("Output contains an unrelated or untracked run")
        else:
            save(manifest, config)
    dist.barrier()
    rows = read_rows(a.data)
    if len(rows) != config["rows"]:
        raise ValueError("Wrong training sample count")
    encoded = encode(tok, rows)
    del rows
    steps = config["optimizer_steps"]
    per_epoch = steps // 2
    optimizer = scheduler = scaler = None
    if root:
        optimizer = bnb.optim.AdamW8bit(params, lr=2e-4, betas=(0.9, 0.999), eps=1e-8, weight_decay=0.01)
        scheduler = get_linear_schedule_with_warmup(optimizer, num_warmup_steps=25, num_training_steps=steps)
        scaler = torch.amp.GradScaler("cuda")
    saved = checkpoints(a.output)
    previous, proof = 0, {}
    if saved:
        path = saved[-1]
        proof = json.loads((path / "progress.json").read_text())
        previous = proof["global_step"]
        if root:
            set_peft_model_state_dict(model, load_file(str(path / "adapter_model.safetensors")))
        states = torch.load(path / "training.pt", map_location="cpu", weights_only=False)
        if root:
            optimizer.load_state_dict(states["optimizer"])
            scheduler.load_state_dict(states["scheduler"])
            scaler.load_state_dict(states["scaler"])
            if not optimizer.state or scheduler.last_epoch != previous:
                raise RuntimeError("Invalid optimizer or learning-rate checkpoint")
        rng_state(states["rng"][rank])
        del states
    exchange(params, gradients=False)
    start_probe = probe(watched)
    if saved and start_probe != proof["adapter_probe_end"]:
        raise RuntimeError("Adapter restoration failed")
    scale = torch.tensor(scaler.get_scale() if root else 0., device=device)
    dist.broadcast(scale, src=0)
    torch.cuda.reset_peak_memory_stats()
    started = time.monotonic()
    target = steps
    if root:
        print(f"TRAIN_BEGIN restored_step={previous} target={target}", flush=True)
    for epoch in range(2):
        for group_index, group in enumerate(epoch_groups(len(encoded), epoch)):
            step = epoch * per_epoch + group_index + 1
            if step <= previous or step > target:
                continue
            local = local_rows(group, rank)
            total_tokens = sum(len(encoded[i]) - 1 for i in group)
            local_tokens = sum(len(encoded[i]) - 1 for i in local)
            retries = 0
            while True:
                for p in params:
                    p.grad = None
                local_loss = torch.zeros((), device=device)
                for start in range(0, len(local), a.microbatch):
                    sequences = [encoded[i] for i in local[start:start + a.microbatch]]
                    tokens = sum(len(ids) - 1 for ids in sequences)
                    with torch.autocast("cuda", dtype=torch.float16):
                        mean = model(**collate(sequences, tok.pad_token_id, device), use_cache=False).loss
                    weighted = mean.float() * (tokens / total_tokens)
                    (scaler.scale(weighted) if root else weighted * scale).backward()
                    local_loss += weighted.detach()
                dist.reduce(local_loss, dst=0, op=dist.ReduceOp.SUM)
                exchange(params, gradients=True)
                status = torch.zeros(3, device=device)
                if root:
                    if not torch.isfinite(local_loss).item():
                        raise FloatingPointError(f"Nonfinite loss at update {step}")
                    old_scale = scaler.get_scale()
                    scaler.unscale_(optimizer)
                    torch.nn.utils.clip_grad_norm_(params, 1.0)
                    scaler.step(optimizer)
                    scaler.update()
                    new_scale = scaler.get_scale()
                    advanced = new_scale >= old_scale
                    if advanced:
                        scheduler.step()
                    status[0], status[1], status[2] = int(advanced), new_scale, local_loss
                dist.broadcast(status, src=0)
                scale = status[1]
                if status[0].item():
                    break
                retries += 1
                if retries > 20:
                    raise FloatingPointError(f"Repeated FP16 overflow at update {step}")
            exchange(params, gradients=False)
            if root:
                print(f"STEP {step}/{steps} rows={len(group)} target_tokens={total_tokens} "
                      f"loss={status[2].item():.6f} retries={retries}", flush=True)
            if step % 25 == 0 or step == target or step % per_epoch == 0:
                evidence = dict(rank=rank, gpu=torch.cuda.get_device_name(), samples=len(local), target_tokens=local_tokens,
                                visible_device=os.environ.get("CUDA_VISIBLE_DEVICES"), probe=probe(watched),
                                peak_reserved_gib=round(torch.cuda.max_memory_reserved()/2**30, 3))
                per_rank = gather(evidence)
                end_probe = per_rank[0]["probe"]
                if any(item["probe"] != end_probe for item in per_rank) or sum(p["samples"] for p in per_rank) != len(group):
                    raise RuntimeError("Training replicas or sample counts disagree")
                if step > max(previous, 1) and start_probe == end_probe:
                    raise RuntimeError("No measured LoRA weight change after a positive-learning-rate step")
                proof = dict(global_step=step, restored_step=previous, epoch=epoch + (group_index+1)/per_epoch,
                             adapter_probe_start=start_probe, adapter_probe_end=end_probe,
                             adapter_probe_changed=start_probe != end_probe, rank_samples=[p["samples"] for p in per_rank],
                             per_rank=per_rank, last_loss=status[2].item(), seconds_this_session=round(time.monotonic()-started, 1))
                states = gather(rng_state())
                if root:
                    write_checkpoint(a.output, model, optimizer, scheduler, scaler, states, proof)
                dist.barrier()
    if root and proof.get("global_step") == steps:
        publish(a.output, tok, config, proof)
    dist.barrier()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "data", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--microbatch", type=int, choices=[1, 2, 4], default=4)
    a = parser.parse_args()
    a.model, a.data, a.output = (p.resolve() for p in (a.model, a.data, a.output))
    rank = int(os.environ.get("LOCAL_RANK", "-1"))
    if int(os.environ.get("WORLD_SIZE", 0)) != 3 or rank not in (0, 1, 2) or rank != int(os.environ["RANK"]):
        raise ValueError("Launch a single node with torchrun --standalone --nproc-per-node=3")
    visible = [v.strip() for v in os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",")]
    if len(visible) != 3 or not all(visible) or len(set(visible)) != 3:
        raise ValueError("The node must expose three distinct allocated GPUs")
    os.environ.update(CUDA_VISIBLE_DEVICES=visible[rank], HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_DATASETS_OFFLINE="1", UNSLOTH_DISABLE_STATISTICS="1", TOKENIZERS_PARALLELISM="false",
                      WANDB_DISABLED="true")
    # Legacy Accelerate/Unsloth occasionally infer cuda:LOCAL_RANK on a one-device worker.
    # Set up our explicit NCCL group only after the single-device model/compiler initializes.
    for key in ("LOCAL_RANK", "LOCAL_WORLD_SIZE", "WORLD_SIZE", "RANK"):
        os.environ.pop(key, None)
    a.output.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        if rank == 0:
            lock = stack.enter_context((a.output / ".train.lock").open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = dict(rows=17508, epochs=2, optimizer_steps=548,
                      world_size=3, global_batch=64, microbatch=a.microbatch, max_length=LENGTH,
                      data_sha256=sha(a.data), base_sha256=WEIGHTS_SHA256, code_sha256=sha(__file__),
                      model_files={p.name: sha(p) for p in sorted(a.model.glob("*.json"))},
                      versions={p: importlib.metadata.version(p) for p in ("torch", "unsloth", "unsloth_zoo",
                                "transformers", "peft", "bitsandbytes", "triton", "xformers", "accelerate")},
                      lora_rank=16, lora_alpha=16, lora_dropout=0, targets=TARGETS, precision="fp16",
                      optimizer="adamw_8bit", lr=2e-4, warmup=25, weight_decay=0.01, seed=SEED)
        if rank == 0 and sha(a.model / "model.safetensors") != WEIGHTS_SHA256:
            raise ValueError(f"Expected {BASE_MODEL} at revision {BASE_REVISION}")
        complete = a.output / "completed.json"
        if complete.exists():
            record = json.loads(complete.read_text())
            if any(record.get(k) != v for k, v in config.items()) or record.get("status") != "complete":
                raise RuntimeError("Existing completed run differs from requested settings")
            if rank == 0:
                if sha(a.output / "lora_model" / "adapter_model.safetensors") != record["adapter_sha256"]:
                    raise RuntimeError("Completed adapter checksum mismatch")
                print("TRAIN_COMPLETE", a.output, flush=True)
            return
        # Older Unsloth writes generated imports under its CWD. Each replica gets a private path.
        work = stack.enter_context(tempfile.TemporaryDirectory(prefix=f"llama-rank{rank}-"))
        os.chdir(work)
        model, tok, params, watched = load_replica(a.model)
        import torch
        import torch.distributed as dist
        torch.cuda.set_device(0)
        dist.init_process_group("nccl", rank=rank, world_size=3, timeout=timedelta(minutes=45))
        try:
            run(a, rank, config, model, tok, params, watched)
        finally:
            dist.destroy_process_group()


if __name__ == "__main__":
    main()
