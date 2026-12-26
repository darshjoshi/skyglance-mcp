# SkyGlance Guide

Ask Claude what's flying above you, and get an answer you can use: "look southeast, about 40° up", not `elevation_deg: 42`.

This plugin is **one skill and nothing else**. It has no server, scripts or hooks, makes no network requests, and asks for no keys. It teaches Claude to:

- pick the right SkyGlance tool for a question about aircraft
- turn angles, distances and altitudes into where to look and what you'll see
- explain callsigns, registrations and squawk codes to a beginner
- say what free flight data can't tell you, instead of guessing

## What you need for live data

Live answers come from the **SkyGlance MCP server**, a separate free and open-source program that runs on your own computer. This plugin doesn't include it or install it. Follow the [SkyGlance setup guide](https://github.com/darshjoshi/skyglance-mcp#quick-start) to add it to Claude Code.

Without the server, the skill can still explain aviation terms and how to spot an aircraft. It will tell you that it can't see live aircraft, and how to set that up.

If you already use the `skyglance` or `skyglance-spotter` plugin, you don't need this one. Both include their own copy of the skill.

## Try asking

- What's flying over me right now?
- What's that plane to the southwest?
- Any A380s in the air?
- Can I see anything tonight?
- What does squawk 7700 mean?

## What to expect

- **Coverage varies.** Positions come from volunteers with radio receivers. Much of Europe, the US and East Asia is covered well. Oceans, Africa and central Asia have large gaps.
- **No schedules.** There are no delays, gates or timetable arrival times in this data.
- **Not for operational use.** Don't rely on it for dispatch or flight safety.

## Privacy

The plugin collects, stores and sends nothing. If you set up the SkyGlance server, it looks up aircraft for you and rounds your location to about 1.1 km first. See its [network access](https://github.com/darshjoshi/skyglance-mcp#network-access) and [privacy policy](https://github.com/darshjoshi/skyglance-mcp#privacy-policy).

Questions: contact@darshjoshi.com, or [open an issue](https://github.com/darshjoshi/skyglance-mcp/issues).

MIT licensed. See [LICENSE.txt](LICENSE.txt).
