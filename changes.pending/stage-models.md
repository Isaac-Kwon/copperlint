### AI chat

- A model per flow stage: *Model per flow stage* in the chat setup gives each flow stage its own service and
  model, for example a large model for the plan and a small one on another machine for assembly steps. Flow and
  Ask chats follow the board's current stage; Planner, Placer and Assembler chats use the stages of their role.
  Every switch is announced with the endpoint board data now goes to, and *What was sent* records the stage and
  model of each request. The table is saved by the daemon (`chat.stage_models` in `settings.json`) without any
  API key text.
