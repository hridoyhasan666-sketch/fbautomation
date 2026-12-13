# Reel backgrounds

Each daily quote reel picks its pictures from the folder that matches the quote's mood.
The quote's `mood:` list in `data/quotes.yaml` says which folders fit, best first.

| Folder | Use for | Light and colour |
| --- | --- | --- |
| `morning/` | hope, new starts, simplicity | soft sunrise glow, pale gold and peach, mist |
| `daylight/` | wit, joy, everyday life, curiosity | clear daylight, warm greens, blue sky, sunlit rooms |
| `golden/` | love, tenderness, gratitude, nostalgia | late-afternoon gold, amber, candle or lamp warmth |
| `dusk/` | reflection, longing, time passing | sunset afterglow, violet and rose, long shadows |
| `night/` | sorrow, solitude, deep thought, the stars | moonlight, deep blue, a single warm lamp |
| `rain/` | melancholy, change, storms | rain on glass, grey-green, wet streets |
| `snow/` | winter, Christmas, quiet hardship | snowfall, white and soft blue, warm windows |

Rules for every image:

- **No faces.** Backs, silhouettes, hands, empty rooms and landscapes only.
- Vertical 9:16, at least 1080 × 1920. Save as JPEG, about 200–400 KB (quality 85).
- Calm and simple, with space in the middle for the caption.
- Name files `<mood>_<scene>_<number>.jpg`, for example `morning_field_mist_01.jpg`.

The pipeline uses the pictures used least recently first, so the more images per folder, the less they repeat.
A reel uses 1 to 3 pictures, depending on how long the quote is.
