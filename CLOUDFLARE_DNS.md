# Move bitcoinlift.com to GitHub Pages with Cloudflare DNS

Do this after the site works at https://sergkor.github.io/horizon.bitcoinlift.com/.

> **Warning:** bitcoinlift.com currently serves a WordPress site (checked December 26, 2026). These steps take it offline. Back it up first, or use a subdomain instead.

## 1. Claim the domain in GitHub

Do this before changing DNS, so nobody else can attach the domain to their own Pages site.

1. Open your **profile** settings (not the repository's), then **Pages → Add a domain**, and enter `bitcoinlift.com`.
2. GitHub shows a TXT record. In Cloudflare, open **bitcoinlift.com → DNS → Records → Add record** and add it with the name `_github-pages-challenge-sergkor`.
3. Back in GitHub, select **Verify**. Keep the TXT record afterwards.
4. In the **repository**, open **Settings → Pages**, enter `bitcoinlift.com` under **Custom domain** and save. A failed DNS check is expected at this point.

No `CNAME` file is needed: GitHub ignores it for sites published by Actions.

## 2. Change the DNS records in Cloudflare

1. Write down or export the current records. Cloudflare hides the WordPress server's address, so the dashboard may be your only copy.
2. In **DNS → Records**, delete the existing `A`, `AAAA` or `CNAME` records for `bitcoinlift.com` and `www`. Leave all other records alone.
3. Add these records, each with **Proxy status: DNS only** (gray cloud) and **TTL: Auto**:

| Type | Name | Content |
| --- | --- | --- |
| A | `@` | `185.199.108.153` |
| A | `@` | `185.199.109.153` |
| A | `@` | `185.199.110.153` |
| A | `@` | `185.199.111.153` |
| AAAA | `@` | `2606:50c0:8000::153` |
| AAAA | `@` | `2606:50c0:8001::153` |
| AAAA | `@` | `2606:50c0:8002::153` |
| AAAA | `@` | `2606:50c0:8003::153` |
| CNAME | `www` | `sergkor.github.io` |

With the proxy on, GitHub sees Cloudflare's addresses instead of its own and may not issue the HTTPS certificate. Do not add wildcard records such as `*.bitcoinlift.com`.

## 3. Switch the site address

1. In `docs/_config.yml`, set:

   ```yaml
   baseurl: ""
   url: "https://bitcoinlift.com"
   ```

2. Publish the change:

   ```bash
   git pull --rebase --autostash origin main
   git commit -am "Use bitcoinlift.com"
   git push origin main
   ```

3. The push starts the **Deploy Pages** workflow, which rebuilds the site in a few minutes. Until then, styles and links on bitcoinlift.com are broken.
4. In **Settings → Pages**, turn on **Enforce HTTPS** once it becomes available (up to 24 hours).

## 4. Check

```bash
dig +short bitcoinlift.com A          # the four 185.199.x.153 addresses
dig +short www.bitcoinlift.com CNAME  # sergkor.github.io.
curl -I https://bitcoinlift.com       # 200, server: GitHub.com
```

| Problem | Fix |
| --- | --- |
| `dig` returns 104.x or 172.67.x addresses | A record is still proxied. Set it to DNS only. |
| GitHub's DNS check fails | Remove leftover `@` or `www` records. Changes can take up to 24 hours. |
| No HTTPS certificate | Remove the custom domain in the repository's Pages settings, enter it again and save. |
| No styles, or links return 404 | `baseurl` is wrong, or the site has not been rebuilt since you changed it. |

To go back to WordPress, restore the saved records and remove the custom domain in GitHub.

Sources: [GitHub custom domains](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/managing-a-custom-domain-for-your-github-pages-site), [GitHub domain verification](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/verifying-your-custom-domain-for-github-pages), [Cloudflare proxy status](https://developers.cloudflare.com/dns/proxy-status/)
