---
layout: default
title: Home
---

Crypto news from many sources, filtered, deduplicated and summarized by AI four times a day. For information only, not investment advice.

## Briefings

{% comment %} site.posts is sorted newest first. {% endcomment %}
{% assign days = site.posts | group_by_exp: "post", "post.date | date: '%Y-%m-%d'" %}
{% for day in days %}
### {{ day.name }}

<ul>
{%- for post in day.items %}
  <li><a href="{{ post.url | relative_url }}">{{ post.date | date: "%H:%M" }} UTC</a></li>
{%- endfor %}
</ul>
{% else %}
No briefings yet.
{% endfor %}

Built with [Horizon](https://github.com/Thysrael/Horizon) (MIT).
