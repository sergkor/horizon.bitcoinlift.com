---
layout: default
title: Crypto Digest
---

Crypto news from many sources, filtered, deduplicated and summarized by AI. For information only, not investment advice.

{% comment %} site.posts is sorted newest first. {% endcomment %}
{% assign days = site.posts | group_by_exp: "post", "post.date | date: '%B %-d, %Y'" %}
{% for day in days %}
<h2>{{ day.name }}</h2>
{% for post in day.items %}{% for story in post.stories %}
<h3><a href="{{ post.url | relative_url }}#{{ story.anchor }}">{{ story.title | escape }}</a></h3>
<p>{{ story.summary | escape }}{% if story.published != "" %} <small style="white-space:nowrap">{{ story.published | escape }}</small>{% endif %}</p>
{% endfor %}{% endfor %}
{% else %}
No news yet.
{% endfor %}
