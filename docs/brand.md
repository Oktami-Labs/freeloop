# freeloop · expression keys

**Little faces. Real work.** freeloop is the product name: lowercase, one word. Its mark is a typographic gesture, not a named character. Even a terminal with no images should feel unmistakably like freeloop.

## Set an expression

Parentheses are the frame. Two eyes and a mouth are the center. One small gesture carries the action: a question mark for thinking, raised hands for work, a sparkle for the finished reply. Leave the space around each face quiet; don’t sprinkle faces through every paragraph.

| Key | Expression | Stock | Use it when… |
|---|---|---|---|
| 01 · Ready | `(•‿•)` | Guava | The input is open and the user has the floor. |
| 02 · Think | `(·_·)?` | Iris | The agent is figuring out its next step. |
| 03 · Work | `(ง•̀_•́)ง` | Aqua | A tool is at work. Writing uses `(•‿•)φ`. |
| 04 · Done | `(ᵔ‿ᵔ)✧` | Pistachio | A reply has finished, not a promise that every command succeeded. |

Use native text first. Size terminal marks by **display cells**, not string length. On web, use a system monospace stack; for tiny icons or the GitHub banner, draw the same strokes as self-contained SVG paths. No web font or color emoji is required. The four phases are examples, not mandatory steps of every run.

## Ink and stock

| Name | Hex | Role |
|---|---|---|
| Blackberry Ink | `#29233A` | Primary type, key outlines, console surface. |
| Rice Paper | `#FFFAF5` | Page ground and type on Blackberry. |
| Pencil | `#5F5669` | Secondary labels on Rice Paper. |
| Grape | `#644390` | Emphasis and keyboard focus on light surfaces. |
| Guava | `#FFD1DC` | Welcome, ready key. |
| Iris | `#E3D8FF` | Thinking, command affordances. |
| Aqua | `#C9E9F1` | Activity, running and writing. |
| Pistachio | `#CBEBCE` | Completion. |

The stocks are backgrounds, **not pastel body text on white**. Put Blackberry on each stock or reverse the pair on a Blackberry surface. In a terminal, set both foreground and background on an expression so it survives a change of terminal theme; the transcript stays in the user’s terminal. Active controls get a dark notch or outline as well as color. Keep labels and state names readable without the color.

## In use

- **Terminal:** one mark in the welcome; later the current expression lives beside the model, not in every message. The activity line, errors, permission requests, decision cards, and billing keep their literal descriptions. No cute refusal, apology, or wink in place of a diagnostic.
- **Web:** the expression pad is a local example. Choose a key to preview a state or copy the face as text. Native radio keys work with arrows, touch and keyboard. Nothing plays automatically. Transitions are off with reduced motion.
- **GitHub:** use [`site/public/banner.svg`](../site/public/banner.svg) on Rice Paper or dark themes; it carries its own Ink ground. The small standalone mark is [`mark.svg`](../site/public/mark.svg). Use accessible alt text for the wordmark; hide decorative faces when their status label is already present.

## Check a change

Run `npm --prefix tui test`. With Node 22.19+ and Chrome installed, `node site/test/browser.mjs` exercises the four keys, narrow layouts, clipboard fallback, contrast, the GitHub artwork and reduced motion against a loopback server. Set `CHROME_BIN` if Chrome is not at the platform default.
