---
title: Rila Live
emoji: 🎥
colorFrom: yellow
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
short_description: Recent short-form video, turned into claims a language model can cite.
---

# Rila Live

Short-form video reaches the ground hours before anything gets written up, and it is unverified, which
is why no model will cite it. This service reads recent reels, keeps only claims it can match to words
actually spoken or shown on screen, and counts how many **independent uploaders** said the same thing.

Open `/live` for the demo page. `/api/ask?q=…` is the REST endpoint. It is also an MCP server.

Source: https://github.com/jay7-tech/rila
