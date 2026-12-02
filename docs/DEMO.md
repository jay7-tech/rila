# Demo script (90 seconds) and backup shot list

## Before you start (5 minutes, every time)

1. `.\rila up` (opens the app signed in). `.\rila demo` (sample places and offers).
2. Submit the real short once beforehand, e.g. `https://youtube.com/shorts/4hs4Jgipkhs`, and wait until it is saved.
   Submitting it live is risky because the average job time is not measured yet; use the saved copy, or submit a second short live while you talk.
3. Browser at 1080p, zoom 110%, dark theme off, tabs closed. Allow location, or the demo centre (Indiranagar) is used.

## The 90 seconds

| Time | Do | Say |
|---|---|---|
| 0:00 | Open **For you**. | "Rila turns the reels I watch into a private map of places and offers, in any language. Everything it saves is backed by proof." |
| 0:10 | Paste the short's link in the add box. Show the job finishing (or open the one you saved earlier). | "It listens, reads the on-screen text, asks an LLM what is on offer, then checks the answer in code." |
| 0:25 | Open the item. Show the **evidence quote and timestamp**. | "The model has to quote the video. A fuzzy-match check confirms the quote really appears, and keeps the second it was said. Items it cannot prove are dropped." |
| 0:40 | Tap the **reliability pips**. | "This score is built from named parts: quote found, how it was seen, map pin, creator track record, repeat mentions. Nothing is a black box." |
| 0:50 | **Near me**. | "Ranked by distance, time left on the offer, and what I like." |
| 1:00 | Press `/`, type `biriyani` (typo). | "BM25 with typo tolerance fused with vector search; it finds Meghana Foods anyway." |
| 1:10 | **For you**; point at the reason chips. | "A small logistic-regression model trained on my likes and hides; it shows why it picked each thing." |
| 1:20 | **Plan** (3 hours). | "It builds a route that fits my time and each offer's window: an orienteering heuristic, cheapest insertion plus 2-opt." |
| 1:28 | Show the green CI badge on GitHub. | "Tests run against the real Postgres image on every push." |

## Backup recording shot list (screen capture, 1080p, no audio needed, add captions)

1. Terminal: `.\rila up` finishing with "Rila is up." (3 s)
2. Browser opens already signed in on **For you** (3 s)
3. Paste a short link, job runs, card appears (8 s, speed up if slow)
4. Card detail: quote + timestamp highlighted (6 s)
5. Reliability pips expanded (5 s)
6. **Near me** list and map (6 s)
7. `/` search with a typo, result appears (6 s)
8. **For you** reason chips (5 s)
9. **Plan** metro line with the time bar (7 s)
10. Terminal: `docker compose exec api python -m app.cli status` (4 s)
11. GitHub Actions run, green (4 s)
