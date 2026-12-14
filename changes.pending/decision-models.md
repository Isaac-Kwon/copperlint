### AI chat

- Decision models for assembly steps: the new services *OpenRouter decision model* and *Other decision model
  server* let the Assembler role use a model that returns probabilities over the step's options instead of
  text, such as Perplexity's pplx-decider (`POST /decisions` in OpenRouter's shape). Each step is one request; a
  new setting *Lowest confidence* leaves a step to copperlint's default policy when the model is less sure
  (`policy:unsure` in the step log). *Load models* lists the decision models OpenRouter offers. A decision model
  can be the model of the `assemble` stage only; other roles refuse it. The evaluation harness takes
  `--provider decisions` and `--min-confidence`.
- NVIDIA's API (build.nvidia.com): the new service *NVIDIA API* (OpenAI-compatible,
  `https://integrate.api.nvidia.com/v1`, `NVIDIA_API_KEY`) for chat models, and *NVIDIA API decision model* for
  the assembler with `perplexity-ai/pplx-decider-v1.3`. The chat sends `max_tokens` to NVIDIA, whose default
  reply limit is 1024 tokens.
- `scripts/decider_server.py`: a small server for a decision model on your own GPU machine. It wraps the
  model's `pplx_decider` package, answers `POST /decisions` and `GET /models` in the shape the chat sends,
  and can require a bearer key. It runs on that machine and imports nothing from copperlint.
