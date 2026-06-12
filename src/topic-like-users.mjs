import { readFile, mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const FEATURES = "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard";

function arg(name, fallback) {
  const index = process.argv.indexOf(name);
  return index === -1 ? fallback : process.argv[index + 1] || fallback;
}

async function loadCookie() {
  const data = JSON.parse(await readFile("credentials/bilibili_credential.json", "utf8"));
  const cookies = data.cookies || {};
  const pairs = [];
  for (const key of ["SESSDATA", "bili_jct", "DedeUserID", "ac_time_value", "buvid3", "buvid4"]) {
    const value = cookies[key] ?? cookies[key.toLowerCase()] ?? data[key.toLowerCase()];
    if (value) pairs.push(`${key}=${value}`);
  }
  return pairs.join("; ");
}

async function getJson(url, cookie, topicId) {
  const resp = await fetch(url, {
    headers: {
      "User-Agent":
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
      "Referer": `https://www.bilibili.com/v/topic/detail?topic_id=${topicId}`,
      "Origin": "https://www.bilibili.com",
      "Accept": "application/json, text/plain, */*",
      "Cookie": cookie,
    },
  });
  const text = await resp.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {
    throw new Error(`Non-JSON response ${resp.status}: ${text.slice(0, 160).replace(/\s+/g, " ")}`);
  }
  if (!resp.ok || json.code !== 0) {
    throw new Error(`API failed ${resp.status}: code=${json.code} message=${json.message}`);
  }
  return json.data;
}

async function getLatest(topicId, limit, cookie) {
  const url = new URL("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/topic");
  url.searchParams.set("topic_id", topicId);
  url.searchParams.set("sort_by", "3");
  url.searchParams.set("page_size", String(limit));
  url.searchParams.set("features", FEATURES);
  const data = await getJson(url, cookie, topicId);
  return data.topic_card_list.items.slice(0, limit).map((item) => item.dynamic_card_item);
}

async function getReactions(dynamicId, topicId, cookie, maxPages = 10) {
  const all = [];
  let offset = "";
  let total = 0;
  let hasMore = false;
  for (let page = 1; page <= maxPages; page++) {
    const url = new URL("https://api.bilibili.com/x/polymer/web-dynamic/v1/detail/reaction");
    url.searchParams.set("id", dynamicId);
    url.searchParams.set("offset", offset);
    url.searchParams.set("web_location", "333.1369");
    const data = await getJson(url, cookie, topicId);
    total = data.total ?? total;
    hasMore = Boolean(data.has_more);
    all.push(...(data.items || []));
    offset = data.offset || "";
    if (!hasMore) break;
  }
  return { total, hasMore, items: all };
}

async function main() {
  const topicId = arg("--topic", process.argv[2] && !process.argv[2].startsWith("--") ? process.argv[2] : "66066");
  const limit = Number(arg("--limit", "10"));
  const maxReactionPages = Number(arg("--max-reaction-pages", "10"));
  const outDir = arg("--out", "captures-like-users");
  const cookie = await loadCookie();
  await mkdir(outDir, { recursive: true });

  const dynamics = await getLatest(topicId, limit, cookie);
  const rows = [];
  for (const dyn of dynamics) {
    const author = dyn.modules?.module_author || {};
    const likeCount = dyn.modules?.module_stat?.like?.count ?? 0;
    const reactions = await getReactions(dyn.id_str, topicId, cookie, maxReactionPages);
    const likes = reactions.items.filter((item) => item.action === "赞了");
    rows.push({
      dynamic_id: dyn.id_str,
      dynamic_type: dyn.type,
      author_name: author.name,
      author_mid: author.mid,
      pub_time: author.pub_time,
      like_count: likeCount,
      reaction_total: reactions.total,
      reaction_has_more_after_limit: reactions.hasMore,
      liked_users: likes.map((item) => ({
        mid: item.mid,
        name: item.name,
        face: item.face,
        desc: item.desc || "",
        attend: item.attend,
      })),
      non_like_reactions: reactions.items
        .filter((item) => item.action !== "赞了")
        .map((item) => ({ action: item.action, mid: item.mid, name: item.name })),
    });
    console.log(
      `${dyn.id_str} ${author.name} ${author.pub_time} like_count=${likeCount} users=${likes.length} total=${reactions.total} more=${reactions.hasMore}`,
    );
  }

  const outPath = join(outDir, `topic_${topicId}_latest_${limit}_like_users.json`);
  await writeFile(outPath, JSON.stringify(rows, null, 2), "utf8");
  console.log(`saved=${outPath}`);
}

main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
