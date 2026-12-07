# Studio review branch

This branch is for review. It does not change the live homepage, Studio,
API, worker, storage, customer entitlement, or paid generation settings.

The branch artifact is `ui/creative.html`, built from `studio/`. It is
designed for the current isolated proGen overlay that already serves
`/creative` and the authenticated generation result endpoints. Do not deploy
it against the historical GitHub main API: that baseline does not have the
deployed quote cap, reference upload, wallet, and simulation result contract.

The form sends an authenticated same-origin quote, uploads a JPEG/PNG
reference if needed, then sends one generated request token and quote cap.
It keeps the same token if the submit response is lost. Once the workflow ID
is known, retry and playback refresh only read that job. Explicit simulations
do not require a media URL. Real playback accepts HTTPS results only. The UI
cannot choose an owner route, provider credentials or live/customer policy.

The review playback, effects, markers, attached audio and transforms are
local. Export writes project JSON, not a rendered or reencoded clip. Gallery
results are in this browser session; the reference cards are illustrative
prompts, not verified output samples. The model slot accurately shows
server-selected routing rather than inventing provider or plan entitlement
controls absent from the active API.

## Reproduce without spending

```sh
python3 scripts/build_studio.py ui/creative.html
python3 scripts/build_studio.py /tmp/progen-studio-preview.html --preview
node --test tests/studio-contract.test.cjs
# UI fixture: optional jsdom installed separately in a temporary prefix
PROGEN_PREVIEW_FILE=/tmp/progen-studio-preview.html node --test tests/studio-ui.test.cjs
```

The owner-only visual review may bundle a locally supplied reference film
with `--reference-film`; the review build uses in-memory fixtures and a CSP
that blocks network requests. The supplied video is not tracked here.
Customer generation must remain simulated. Only deploy the reviewed Studio UI
with explicit owner approval and after the current live-readiness checks.

## Future model showcase: reference only

For future consideration: per-model examples with original prompts, hover-to-play where applicable, Copy Prompt and Use Prompt, capabilities and settings, pricing, and subscription eligibility. Use commercially permitted examples and label illustrative material; never pass it off as model output. Admin-managed content is a future idea only.

Do not implement or assign the showcase or admin controls now. Keep the reviewed Studio frontend and layout unchanged. The only current engineering priority is validating the existing Studio against the verified proGen API in isolation, using free fixtures/simulation. Mouza coordinates and reviews; Codex handles integration. No production changes or additional spending.
