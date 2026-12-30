# gha-chrome

Opens Chrome or an Ubuntu GNOME desktop on a GitHub Actions runner in your browser.

- **With one click:** https://github30.github.io/gha-chrome/ asks you to sign in with GitHub, forks this repository to your
  account, starts the workflow there and opens it when it is ready. Only use it for development and testing, as
  [GitHub's terms](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions)
  demand.
- **By hand:** run "Chrome Tunnel" or "GNOME Tunnel" from the Actions tab and open the URL that it shows. Enter a password
  there, as anyone can read the URL in a public repository.

Drop files onto the screen or paste them there to use them in Chrome or GNOME. They are also saved in its downloads folder.
Text and pictures that you copy there are also in your own clipboard.

## Setting up the page

The page `docs/index.html` is on GitHub Pages. It uses the Cloudflare Worker in `worker`, which holds the secret of a GitHub App
and the visitors' tokens, and only forks this repository and starts, checks and stops the workflows in the fork. To set up your own:

1. Change the names and addresses at the top of `worker/index.js`, in `worker/wrangler.toml` and in `docs/index.html`.
2. In `worker`, run `npx wrangler deploy`, and `npx wrangler secret put` for `SESSION_KEY` and `SETUP_KEY` with long random texts.
3. Open `https://<worker>/setup?key=<SETUP_KEY>` to create the GitHub App, and install it. This only works once.
