# Set up Google AdSense on bitcoinlift.com

The code is already in the site's layout. It turns on when you add your publisher ID.

> **Approval is not certain.** Google's policy says not to place ads on "automatically generated content without manual review or curation", and AdSense asks for original content. This site publishes AI summaries of other outlets' news with no human review. Reviewing stories before they go out and adding your own writing would improve the chances.

## 1. Get your publisher ID

1. Sign in or sign up at [adsense.google.com](https://adsense.google.com). You must be 18 or over.
2. Open **Sites → New site**, enter `bitcoinlift.com`, and save. If it is already listed from the old WordPress site, open it instead.
3. Open **Account → Settings → Account information** and copy the **Publisher ID**. It looks like `pub-1234567890123456`.

## 2. Add a privacy policy

AdSense requires one, and the site does not have it yet. Create `docs/privacy.md`, starting with:

```
---
layout: default
title: Privacy Policy
permalink: /privacy/
---
```

It must say at least that:

- third-party vendors, including Google, use cookies to serve ads based on earlier visits to this and other sites;
- visitors can opt out of personalized ads in [Google Ads Settings](https://www.google.com/settings/ads) or at [aboutads.info](https://www.aboutads.info);
- the site uses Google Analytics, which also sets cookies.

Link to it from the bottom of `docs/index.md`: `[Privacy Policy](/privacy/)`.

## 3. Turn on the code

Use your own ID in both places, with `pub-` but without `ca-`.

1. In `docs/_config.yml`:

   ```yaml
   adsense_publisher_id: "pub-1234567890123456"
   ```

2. Create `docs/ads.txt` with this one line. It tells advertisers that you are allowed to sell the site's ads:

   ```
   google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0
   ```

3. Publish:

   ```bash
   git pull --rebase --autostash origin main
   git add docs
   git commit -m "Turn on AdSense"
   git push origin main
   ```

4. After a few minutes, check:

   ```bash
   curl -s https://bitcoinlift.com/ | grep adsbygoogle
   curl https://bitcoinlift.com/ads.txt
   ```

## 4. Ask Google for a review

In AdSense, open **Sites**, select the site, choose **AdSense code snippet**, tick the box that says you placed the code, then select **Verify** and **Request review**. A review usually takes a few days, sometimes 2–4 weeks. No ads appear before approval.

## 5. Set up the consent message

To show personalized ads to visitors in the EEA, the UK and Switzerland, you need a consent message from a provider certified by Google. Google's own is built in: open **Privacy & messaging → European regulations → Manage** and create a message for the site. It needs no code changes.

Google Analytics runs without asking for consent today, so check whether that is acceptable for your European visitors.

## 6. Turn on the ads

After approval, open **Ads**, select the pencil next to the site, turn on **Auto ads**, then **Apply to site**. Google chooses the positions. Ads can take up to an hour to appear.

Do not click your own ads: Google can close the account for it.

To turn ads off, set `adsense_publisher_id` back to `""` and push.

Menu names can change. Sources: [connect a site](https://support.google.com/adsense/answer/7584263), [ads.txt](https://support.google.com/adsense/answer/12171612), [Auto ads](https://support.google.com/adsense/answer/9261307), [consent](https://support.google.com/adsense/answer/13554116), [privacy policy](https://support.google.com/adsense/answer/1348695), [ads and content policy](https://support.google.com/publisherpolicies/answer/11112688)
