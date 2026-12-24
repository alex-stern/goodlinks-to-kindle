# Tag scheme (example)

A made-up scheme to start from. Your own lives in `data/tags.md` (personal, not in git); start it with
`mkdir -p data && cp tags.example.md data/tags.md` and edit freely. Tags drive bundles (`./export.py --tag ...`), so
they describe topics, not formats or workflow. The cleanup workflow (CLAUDE.md) follows `data/tags.md`
and changes it only with the owner's approval.

## Rules
- 1-3 tags per article; every article gets at least one.
- Articles about building with AI get `ai_tools`, not also `programming`.
- Never together: `ai_tools`, `programming`
- If the title and summary don't make the topic clear, read the article's opening
  (`./library.py excerpt ID`) before tagging. Never guess.
- Workflow tags are never touched: `kindle-test` (used by `fetch_samples.sh`).

A plan that breaks a "Never together" line is refused by `./library.py review` and `apply`. Add as many as you need.

## Tags

| Tag | Covers |
|---|---|
| `ai_tools` | Building with AI, and using it at work |
| `ai_news` | What is new in AI, and what it means |
| `programming` | Languages, systems, how things work |
| `design` | Interfaces, products, type, architecture |
| `money` | Economics and personal finance |
| `health` | Medicine, sleep, exercise |
| `history` | People and events |
| `food` | Cooking, restaurants, growing things |
| `travel` | Places, and getting there |
