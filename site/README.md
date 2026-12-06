# Project website

Static one-page site (`index.html`, `img/`), built from the Figma frame "Website v2 — zenos-os.org"
(file x0pQlpFnMH8BpNDARH7LlJ, node 64:2). The Figma file is the source of the design.

No build step: any static host serves this folder. `CNAME` holds the domain for hosts that read it.
Links assume the GitHub organization ; change them in one place with
`sed -i 's#github.com/zenos-org#github.com/NEWORG#g' site/index.html` if the name differs.

## Publishing

zenos-os.org and www.zenos-os.org are served by a Cloudflare Worker with static assets (free plan), configured in
`tools/site-worker/wrangler.toml`, so that the zone's settings apply (TLS 1.3 only; Cloudflare Pages hostnames
cannot have a minimum TLS version). Publish the `site/` folder of main with:

    cd feedback && npx wrangler deploy --config ../tools/site-worker/wrangler.toml

`.assetsignore` keeps this README off the site. The old Pages project (zenos-site) no longer serves the domain.
