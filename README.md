# OR-Toolformer

Training Large Language Models for Structured Solver-Call Generation Using Solver-Verified Synthetic Data

This repository contains the training and generated test data, LoRA adapters, and code for OR-Toolformer. The table maps the Llama conditions in Table 9 to the files used for each one.

| Table 9 condition | Training data | Adapter |
| --- | --- | --- |
| OR-Toolformer (also reported in Table 6) | `Dataset/Merge_Chat5_for_Train.xlsx` | `Unsloth-SFT-Llama-3.1-8B-Instruct-Lora/` |
| Without OR fine-tuning | None | Use the instruction-tuned Llama base directly |
| With rejected responses | `Dataset/Train_With_Rejected_Responses.xlsx` | `Unsloth-SFT-Llama-3.1-8B-Instruct-Lora-Rejected-Responses/` |

The two training sets contain the same 17,508 prompts in the same order. The first uses verified Gemini-2.0-Flash responses. The second substitutes Qwen-Plus (`qwen-plus-2025-01-25`) responses that failed solver verification for 4,444 targets, keeping the other 13,064. Training reads the `system`, `user` and `assistant` columns. `Dataset/CombOpt.xlsx` is the separately generated test set of 175 problems.

## Evaluate Table 9

Use the four benchmark files at the linked dataset versions. Place them in one directory and keep their filenames.

| Dataset | Files | Problems |
| --- | --- | ---: |
| [NL4Opt](https://huggingface.co/datasets/CardinalOperations/NL4OPT/tree/98da4f57462f03c0c8d44211647be87acd649d20) | `NL4OPT_with_optimal_solution.json` | 245 |
| [MAMO](https://huggingface.co/datasets/CardinalOperations/MAMO/tree/3bcf40b1a3e9b175a0a445fdb1b131bc26f968d8) | `MAMO_EasyLP.json`, `MAMO_ComplexLP.json` | 652, 211 |
| [IndustryOR](https://huggingface.co/datasets/CardinalOperations/IndustryOR/tree/b00811923f167cdf4ae1677c33cd61d4eea78f48) | `IndustryOR.json` | 100 |

Run the commands below from the repository root. The predictor loads the pinned 4-bit Llama-3.1-8B-Instruct base and the supplied tokenizer. For a downloaded copy of the base, pass `--model-snapshot /path/to/model`. Each command saves predictions in the output file named on its command line and resumes from that file if interrupted.

```bash
BENCHMARK_DIR=/path/to/the/four/json/files
ADAPTER=Unsloth-SFT-Llama-3.1-8B-Instruct-Lora-Rejected-Responses
mkdir -p outputs

python Pred/predict_benchmarks.py "$BENCHMARK_DIR" outputs/untuned.sqlite
python Pred/score_benchmarks.py "$BENCHMARK_DIR" outputs/untuned.sqlite

python Pred/predict_benchmarks.py "$BENCHMARK_DIR" outputs/rejected.sqlite --adapter "$ADAPTER"
python Pred/score_benchmarks.py "$BENCHMARK_DIR" outputs/rejected.sqlite --diagnose-easylp
```

Both conditions use the same IP, LP and MILP tool descriptions and greedy decoding. The scoring script executes parsed calls with COPT and reports optimum-matching accuracy. The optional EasyLP diagnostic changes binary declarations to general integers in models for which the solver found no optimum. The OR-Toolformer row in Table 9 reproduces the scores reported in Table 6. The prediction and scoring commands above correspond to the other two rows.

## Training and response generation

For training on verified responses, use `Train/SFT.py` with a local base model. For the rejected-response condition, use the supplied workbook and matching training entry point. The distributed entry point requires Linux and three CUDA GPUs. The local base for that command is [the Unsloth 4-bit model at revision f15c379](https://huggingface.co/unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit/tree/f15c379fb32bb402fa06a7ae9aecb1febf4b79ec).

```bash
mkdir -p outputs/verified
python Train/SFT.py --model_path /path/to/llama-base \
  --data_path Dataset/Merge_Chat5_for_Train.xlsx --output_path outputs/verified

CUDA_VISIBLE_DEVICES=0,1,2 torchrun --standalone --nproc-per-node=3 \
  Train/SFT-Rejected-Responses.py --model /path/to/pinned-4bit-base \
  --data Dataset/Train_With_Rejected_Responses.xlsx --output outputs/rejected-training
```

`OpToolGen/` contains the generation and verification code. The seven problem-specific directories contain the Gemini prompts and checks. In `OpToolGen/ResponseTargets/`, `generate_responses.py` requests one Qwen-Plus response per problem and `build_targets.py` applies the checks in `verify_calls.py` to construct a training workbook. The packaged workbooks are the inputs used for the reported training runs. Generating another set of responses requires access to the specified model and can produce different text.


To generate candidate responses, set `DASHSCOPE_API_KEY` and `DASHSCOPE_BASE_URL` for your own account. The base URL is the Beijing OpenAI-compatible endpoint, ending in `/compatible-mode/v1`. The second command runs the verifier and writes the resulting targets. Training with the released workbook can be run directly without API access.

```bash
mkdir -p outputs
python OpToolGen/ResponseTargets/generate_responses.py \
  --base-url "$DASHSCOPE_BASE_URL" --responses outputs/candidates.jsonl
python OpToolGen/ResponseTargets/build_targets.py \
  --responses outputs/candidates.jsonl --output outputs/train_targets.xlsx
```

`Tools/` contains the implementations of the eleven solver interfaces. Set `NEOS_EMAIL` to your contact email when using a tool that submits to NEOS. The Table 9 scoring command uses a local COPT installation.

## Software

The verified-target training and generation code uses the dependencies in `requirements.txt`. Use separate Python environments for the Table 9 runs. The following versions were used for the reported results.

| Package | Untuned inference | Rejected-response training and inference |
| --- | --- | --- |
| PyTorch | 2.11.0+cu130 | 2.6.0+cu124 |
| Unsloth | 2026.11.12 | 2025.5.9 |
| Transformers | 4.57.6 | 4.51.3 |
| PEFT | 0.21.2 | 0.15.2 |
| bitsandbytes | 0.50.2 | 0.45.5 |

The benchmark scripts require Python 3.11 or later. The rejected-response training environment also used unsloth_zoo 2025.5.11, TRL 0.15.2, Accelerate 1.6.0, xFormers 0.0.29.post3, Triton 3.2.0 and openpyxl 3.1.5. For local scoring, install `coptpy==8.0.6` and use a COPT license suitable for the models being solved. The response verification scripts also use `ortools==9.11.4210` and `openpyxl==3.1.5`.

## Llama model attribution

Built with Llama. The following notice and agreement accompany the Llama model materials in this package.

Llama 3.1 is licensed under the Llama 3.1 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved.

<details>
<summary>Llama 3.1 Community License Agreement</summary>

LLAMA 3.1 COMMUNITY LICENSE AGREEMENT

 Llama 3.1 Version Release Date: July 23, 2024

“Agreement” means the terms and conditions for use, reproduction, distribution and modification of the Llama Materials set forth herein.

“Documentation” means the specifications, manuals and documentation accompanying Llama 3.1 distributed by Meta at https://llama.meta.com/doc/overview.

“Licensee” or “you” means you, or your employer or any other person or entity (if you are entering into this Agreement on such person or entity’s behalf), of the age required under applicable laws, rules or regulations to provide legal consent and that has legal authority to bind your employer or such other person or entity if you are entering in this Agreement on their behalf.

“Llama 3.1” means the foundational large language models and software and algorithms, including machine-learning model code, trained model weights, inference-enabling code, training-enabling code, fine-tuning enabling code and other elements of the foregoing distributed by Meta at https://llama.meta.com/llama-downloads.

“Llama Materials” means, collectively, Meta’s proprietary Llama 3.1 and Documentation (and any portion thereof) made available under this Agreement.

“Meta” or “we” means Meta Platforms Ireland Limited (if you are located in or, if you are an entity, your principal place of business is in the EEA or Switzerland) and Meta Platforms, Inc. (if you are located outside of the EEA or Switzerland). 

By clicking “I Accept” below or by using or distributing any portion or element of the Llama Materials, you agree to be bound by this Agreement.

1. License Rights and Redistribution. 
    a. Grant of Rights. You are granted a non-exclusive, worldwide, non-transferable and royalty-free limited license under Meta’s intellectual property or other rights owned by Meta embodied in the Llama Materials to use, reproduce, distribute, copy, create derivative works of, and make modifications to the Llama Materials.  

    b. Redistribution and Use.  

          i. If you distribute or make available the Llama Materials (or any derivative works thereof), or a product or service (including another AI model) that contains any of them, you shall (A) provide a copy of this Agreement with any such Llama Materials; and (B) prominently display “Built with Llama” on a related website, user interface, blogpost, about page, or product documentation. If you use the Llama Materials or any outputs or results of the Llama Materials to create, train, fine tune, or otherwise improve an AI model, which is distributed or made available, you shall also include “Llama” at the beginning of any such AI model name.

          ii. If you receive Llama Materials, or any derivative works thereof, from a Licensee as part of an integrated end user product, then Section 2 of this Agreement will not apply to you. 

          iii. You must retain in all copies of the Llama Materials that you distribute the following attribution notice within a “Notice” text file distributed as a part of such copies: “Llama 3.1 is licensed under the Llama 3.1 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved.”

          iv. Your use of the Llama Materials must comply with applicable laws and regulations (including trade compliance laws and regulations) and adhere to the Acceptable Use Policy for the Llama Materials (available at https://llama.meta.com/llama3_1/use-policy), which is hereby incorporated by reference into this Agreement.
  
2. Additional Commercial Terms. If, on the Llama 3.1 version release date, the monthly active users of the products or services made available by or for Licensee, or Licensee’s affiliates, is greater than 700 million monthly active users in the preceding calendar month, you must request a license from Meta, which Meta may grant to you in its sole discretion, and you are not authorized to exercise any of the rights under this Agreement unless or until Meta otherwise expressly grants you such rights.

3. Disclaimer of Warranty. UNLESS REQUIRED BY APPLICABLE LAW, THE LLAMA MATERIALS AND ANY OUTPUT AND RESULTS THEREFROM ARE PROVIDED ON AN “AS IS” BASIS, WITHOUT WARRANTIES OF ANY KIND, AND META DISCLAIMS ALL WARRANTIES OF ANY KIND, BOTH EXPRESS AND IMPLIED, INCLUDING, WITHOUT LIMITATION, ANY WARRANTIES OF TITLE, NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE. YOU ARE SOLELY RESPONSIBLE FOR DETERMINING THE APPROPRIATENESS OF USING OR REDISTRIBUTING THE LLAMA MATERIALS AND ASSUME ANY RISKS ASSOCIATED WITH YOUR USE OF THE LLAMA MATERIALS AND ANY OUTPUT AND RESULTS.

4. Limitation of Liability. IN NO EVENT WILL META OR ITS AFFILIATES BE LIABLE UNDER ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, TORT, NEGLIGENCE, PRODUCTS LIABILITY, OR OTHERWISE, ARISING OUT OF THIS AGREEMENT, FOR ANY LOST PROFITS OR ANY INDIRECT, SPECIAL, CONSEQUENTIAL, INCIDENTAL, EXEMPLARY OR PUNITIVE DAMAGES, EVEN IF META OR ITS AFFILIATES HAVE BEEN ADVISED OF THE POSSIBILITY OF ANY OF THE FOREGOING.
 
5. Intellectual Property.

    a. No trademark licenses are granted under this Agreement, and in connection with the Llama Materials, neither Meta nor Licensee may use any name or mark owned by or associated with the other or any of its affiliates, except as required for reasonable and customary use in describing and redistributing the Llama Materials or as set forth in this Section 5(a). Meta hereby grants you a license to use “Llama” (the “Mark”) solely as required to comply with the last sentence of Section 1.b.i. You will comply with Meta’s brand guidelines (currently accessible at https://about.meta.com/brand/resources/meta/company-brand/). All goodwill arising out of your use of the Mark will inure to the benefit of Meta.

    b. Subject to Meta’s ownership of Llama Materials and derivatives made by or for Meta, with respect to any derivative works and modifications of the Llama Materials that are made by you, as between you and Meta, you are and will be the owner of such derivative works and modifications.

    c. If you institute litigation or other proceedings against Meta or any entity (including a cross-claim or counterclaim in a lawsuit) alleging that the Llama Materials or Llama 3.1 outputs or results, or any portion of any of the foregoing, constitutes infringement of intellectual property or other rights owned or licensable by you, then any licenses granted to you under this Agreement shall terminate as of the date such litigation or claim is filed or instituted. You will indemnify and hold harmless Meta from and against any claim by any third party arising out of or related to your use or distribution of the Llama Materials.

6. Term and Termination. The term of this Agreement will commence upon your acceptance of this Agreement or access to the Llama Materials and will continue in full force and effect until terminated in accordance with the terms and conditions herein. Meta may terminate this Agreement if you are in breach of any term or condition of this Agreement. Upon termination of this Agreement, you shall delete and cease use of the Llama Materials. Sections 3, 4 and 7 shall survive the termination of this Agreement. 

7. Governing Law and Jurisdiction. This Agreement will be governed and construed under the laws of the State of California without regard to choice of law principles, and the UN Convention on Contracts for the International Sale of Goods does not apply to this Agreement. The courts of California shall have exclusive jurisdiction of any dispute arising out of this Agreement.

</details>
