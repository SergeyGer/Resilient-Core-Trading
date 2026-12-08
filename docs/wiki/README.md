# Wiki sources

The eight guides below are the editable source of the repository Wiki. Keep file names stable:
they map one-to-one to wiki page titles.

| Source | Wiki page |
| --- | --- |
| `00-Market-Context.md` | Market Context and Relevance |
| `01-Overview-and-Streaming-Demo.md` | Overview and Streaming Demo |
| `02-Domain-and-Units.md` | Domain and Units |
| `03-Architecture-and-Contracts.md` | Architecture and Contracts |
| `04-Architecture-Decisions.md` | Architecture Decisions |
| `05-Analyst-and-AI-Extensions.md` | Analyst and AI Extensions |
| `06-SRE-and-Failure-Drills.md` | SRE and Failure Drills |
| `07-Deployment-and-Releases.md` | Deployment and Releases |

Publish with `scripts/sync_wiki.sh`. The script strips nothing; write pages that render on the
Wiki as standalone documents (no repository-relative Markdown links that the Wiki cannot serve).
