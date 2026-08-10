---
name: share-page
description: Deploy a generated html-craft HTML page and return a live Vercel URL
---
# Share HTML Craft Page

Share a generated HTML file via Vercel. Returns a live URL with no authentication required when a Pi-compatible `vercel-deploy` skill is installed.

Share only when `scripts/share.sh` and compatible `vercel-deploy` tooling are both present. When either is missing, keep the page local and give the user its path — a failed deploy attempt is worse than no deploy.

## Usage

```
/share-page <file-path>
```

**Arguments:**
- `file-path` - Path to the HTML file to share (required)

**Examples:**
```
/share-page ~/.agent/diagrams/my-diagram.html
/share-page /tmp/html-craft-output.html
```

## How It Works

1. Finds the `html-craft` skill directory for the current harness
2. Copies your HTML file to a temp directory as `index.html`
3. Deploys via the Pi-compatible `vercel-deploy` skill
4. Returns a live URL immediately

## Requirements

- **vercel-deploy skill** - Required for deployment. In Pi, install with: `pi install npm:vercel-deploy`

No Vercel account, Cloudflare account, or API keys needed. The deployment is "claimable" — you can transfer it to your Vercel account later if you want.

## Script Location

Locate `scripts/share.sh` in the skill directory you were loaded from, rather than assuming an install path, then run it with the HTML file path:

```bash
bash /absolute/path/to/html-craft/scripts/share.sh <file>
```

The script prints a public-deployment warning on every run. On a terminal it then asks for confirmation. Pass `--yes` to skip that prompt, and confirm with the user first — the deployment is public. A non-interactive caller skips the prompt automatically, so the warning is the only notice the user gets.

Common locations include `~/.pi/agent/skills/html-craft/scripts/share.sh`, `~/.codex/skills/html-craft/scripts/share.sh`, `~/.config/opencode/skill/html-craft/scripts/share.sh`, or `./plugins/html-craft/scripts/share.sh` from a repository checkout.

The script currently looks for the Pi-compatible `vercel-deploy` script in the standard Pi skill locations. Other harnesses can generate and open HTML normally, but sharing requires that dependency to be available in a compatible location.

## Output

```
Sharing my-diagram.html...

✓ Shared successfully!

Live URL:  https://skill-deploy-abc123.vercel.app
Claim URL: https://vercel.com/claim-deployment?code=...
```

The script also outputs JSON for programmatic use:
```json
{"previewUrl":"https://...","claimUrl":"https://...","deploymentId":"...","projectId":"..."}
```

## Notes

- Deployments are **public** — anyone with the URL can view
- Preview deployments have a configurable retention period (default: 30 days)
- Each share creates a new deployment with a unique URL
