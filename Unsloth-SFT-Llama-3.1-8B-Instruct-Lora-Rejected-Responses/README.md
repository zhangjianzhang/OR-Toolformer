---
base_model: unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit
library_name: peft
license: llama3.1
---

# Llama-3.1-8B-Instruct with rejected responses

Built with Llama. This LoRA adapter corresponds to the **With rejected responses** row in Table 9. Of the 17,508 training targets, 4,444 are Qwen-Plus (2025-01-25) responses that failed solver verification. The other targets are the verified Gemini-2.0-Flash responses.

The training base is [the 4-bit Unsloth Llama-3.1-8B-Instruct model](https://huggingface.co/unsloth/Meta-Llama-3.1-8B-Instruct-bnb-4bit/tree/f15c379fb32bb402fa06a7ae9aecb1febf4b79ec). It was loaded at revision `f15c379fb32bb402fa06a7ae9aecb1febf4b79ec`. Load this base and apply the adapter with PEFT.

Llama 3.1 is licensed under the Llama 3.1 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved.
