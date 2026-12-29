# gha-chrome

Opens Chrome or an Ubuntu GNOME desktop on a GitHub Actions runner in your browser.

- **With one click:** https://github30.github.io/gha-chrome/ starts it and opens it when it is ready. It asks once for a
  [fine-grained token](https://github.com/settings/personal-access-tokens/new) for this repository with the permission
  "Actions: Read and write", which stays in your browser.
- **By hand:** run "Chrome Tunnel" or "GNOME Tunnel" from the Actions tab and open the URL that it shows. Enter a password
  there, as anyone can read the URL in a public repository.

To use your own copy, fork the repository, enable the workflows in the Actions tab, and choose the folder `/docs` of `main`
under Settings → Pages.
