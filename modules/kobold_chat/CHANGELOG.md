# kobold_chat changelog

## 1.0.1

- The album tools use the albums service and are offered only while the albums module is on.
- Setting a description goes through the metadata service without a fallback.
- Load order: loads after albums, books, embedding, ownership, reorganize and tagging when enabled (none of them is required).

## 1.1.0

- Chat now uses a passthrough instead of requiring the manager to run it. This uses the VLM module when its pointed somewhere else.
- llama-server is detected (no /api/extra/version) and its web UI is served at /chat/ from its root; /chatk/ (KoboldAI Lite) explains that it needs koboldcpp. llama-server's /slots is refused, and /lora-adapters is admin only.
- Minimum response tokens (default 1024): a page asking for fewer gets this many, so a thinking model is not cut off mid-reasoning. -1 / unset are left to the server.
- Thinking (model default / on / off) sends chat_template_kwargs.enable_thinking unless the page sets it.
- The tool loop drops <think> blocks from the assistant turns it sends back, keeps each round's reasoning in the non-streamed trace, and waits up to an hour for a reply.

## 1.1.1

- The model server's API key is never sent to the browser or the desktop app again (the box says that one is saved; type to replace it, Remove clears it) and is encrypted in app_config.json.
- A key is trimmed, an empty one is the default (none), and one with spaces or line breaks in it is refused.
