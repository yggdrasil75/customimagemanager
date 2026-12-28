# vlm changelog

## 1.2.1

- Descriptions are appended through the metadata service without a fallback.
- American spelling (normalized).
- Load order: loads after boxes, books and tagging when enabled (none of them is required).
- The `regions` action target adds boxes through the boxes service (an overlapping box fills the existing region) and new class names with `add_classes` instead of editing the class list; with the boxes module off it writes no regions (logged), the picker gets none with a note and a bulk run's reply carries the note.
- The bulk and comic Run AI controls need write on `ai.llm`; the dead per-file `runLLM` script is gone; the flag note is translated.

## 1.3.0

- Run AI on the selection is a declared button whose choice of action is filled per request; `bulk_llm` answers with a message.
- The actions editor in the module's settings tab is a declared rows field (name, target dropdown, prompt). actions.js keeps the comic reader's picker.
- Max output tokens (oai_max_tokens, default 1024; was a fixed 1000): thinking models spend their reasoning from the same budget. 0 leaves it to the server; a server that refuses the number (over its context or the model's cap) is asked again without it.
- Thinking (oai_thinking: model default / on / off) sends chat_template_kwargs.enable_thinking (Qwen3 and other hybrid models on llama.cpp, vLLM, SGLang, koboldcpp --jinja).
- <think> blocks left in a reply's content move to reasoning_content and are never parsed as the answer. Calls wait up to an hour.
- Hierarchical tags: AI tag answers keep their namespace and levels (character:garfield, location:usa|ohio) instead of being flattened; each level is cleaned on its own, and only the tagging module's namespaces count as prefixes. With Hierarchical AI tags on (default), tag prompts list those namespaces (not general or people) so the model can use them.

## 1.4.0

- The action picker, its routes (`/api/ai/actions`, `/api/ai/run`, `/api/ai_actions`, `/api/bulk_llm`, `/api/run_llm`) and the prompt list moved to the new actions module (the old routes still answer there). This module now adds one action kind, **Prompt (vision LLM)**: presets made in Settings -> Actions with a name, where the answer goes and the prompt. Your old actions are moved over once.
- Every other action (detect, OCR, pose, segment, upscale, barcodes...) runs without this module; only prompt presets and Smart tag need it. An unset endpoint or model answers with a message instead of failing.
- The settings tab is named Vision LLM and shows this module's settings (they were only in Modules). actions.js is gone.
- A prompt preset's prompt is a large text box (Settings -> Actions, the arrow on its line), its target labeled "Where the answer goes".

## 1.4.1

- The API key and the confirming API key: each is never sent to the browser or the desktop app again (the box says that one is saved; type to replace it, Remove clears it) and is encrypted in app_config.json.
- A key is trimmed, an empty one is the default (none), and one with spaces or line breaks in it is refused.

## 1.4.2

- Asking the LLM server for its models runs as a listed service thread.
