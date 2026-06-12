import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";

const API_BASE = "https://api.bilibili.com";
const FEATURES = "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard";

function parseArgs(argv) {
  const opts = {
    topicId: "",
    pages: 1,
    foldPages: 1,
    sortBy: 0,
    limit: 0,
    pageSize: 20,
    outDir: "captures",
  };

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith("--") && !opts.topicId) {
      opts.topicId = arg;
    } else if (arg === "--pages") {
      opts.pages = Number(argv[++i] || 1);
    } else if (arg === "--fold-pages") {
      opts.foldPages = Number(argv[++i] || 1);
    } else if (arg === "--sort") {
      const value = argv[++i] || "0";
      opts.sortBy = value === "latest" ? 3 : value === "hot" ? 2 : Number(value);
    } else if (arg === "--limit") {
      opts.limit = Number(argv[++i] || 0);
    } else if (arg === "--page-size") {
      opts.pageSize = Number(argv[++i] || 20);
    } else if (arg === "--out") {
      opts.outDir = argv[++i] || opts.outDir;
    }
  }

  if (!opts.topicId || !/^\d+$/.test(opts.topicId)) {
    throw new Error("Usage: node topic-capture.mjs <topic_id> [--pages 2] [--fold-pages 1] [--sort 0] [--out captures]");
  }
  if (opts.limit > 0) {
    opts.pages = Math.max(opts.pages, Math.ceil(opts.limit / opts.pageSize));
  }
  return opts;
}

function headers(topicId) {
  const h = {
    "User-Agent":
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Referer": `https://www.bilibili.com/v/topic/detail?topic_id=${topicId}`,
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
  };
  if (process.env.BILI_COOKIE) {
    h.Cookie = process.env.BILI_COOKIE;
  }
  return h;
}

async function getJson(path, params, topicId) {
  const url = new URL(path, API_BASE);
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(key, String(value));
    }
  }

  const resp = await fetch(url, { headers: headers(topicId) });
  const text = await resp.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {
    throw new Error(`Non-JSON response from ${url}: ${text.slice(0, 300)}`);
  }
  if (!resp.ok || json.code !== 0) {
    throw new Error(`API failed ${url}: http=${resp.status} code=${json.code} message=${json.message}`);
  }
  return { url: url.toString(), json };
}

function summarizeItem(item) {
  const dyn = item.dynamic_card_item || {};
  const modules = dyn.modules || {};
  const author = modules.module_author || {};
  const stat = modules.module_stat || {};
  const desc = modules.module_dynamic?.desc?.text || "";
  return {
    topic_type: item.topic_type,
    dynamic_id: dyn.id_str,
    dynamic_type: dyn.type,
    author: author.name,
    mid: author.mid,
    pub_time: author.pub_time,
    pub_ts: author.pub_ts,
    like: stat.like?.count,
    comment: stat.comment?.count,
    forward: stat.forward?.count,
    text: desc.replace(/\s+/g, " ").slice(0, 160),
  };
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  await mkdir(opts.outDir, { recursive: true });

  const top = await getJson(
    "/x/topic/web/details/top",
    { topic_id: opts.topicId, source: "Web" },
    opts.topicId,
  );
  await writeFile(
    join(opts.outDir, `topic_${opts.topicId}_top.json`),
    JSON.stringify(top, null, 2),
    "utf8",
  );

  const feedPages = [];
  let offset = "";
  let seen = 0;
  for (let page = 1; page <= opts.pages; page++) {
    const feed = await getJson(
      "/x/polymer/web-dynamic/v1/feed/topic",
      {
        topic_id: opts.topicId,
        sort_by: opts.sortBy,
        offset,
        page_size: opts.limit > 0 ? Math.min(opts.pageSize, opts.limit - seen) : opts.pageSize,
        features: FEATURES,
      },
      opts.topicId,
    );
    const list = feed.json.data?.topic_card_list || {};
    feedPages.push({ page, ...feed });
    seen += (list.items || []).length;
    offset = list.offset || "";
    if (opts.limit > 0 && seen >= opts.limit) break;
    if (!list.has_more) break;
  }
  await writeFile(
    join(opts.outDir, `topic_${opts.topicId}_feed.json`),
    JSON.stringify(feedPages, null, 2),
    "utf8",
  );

  const foldPages = [];
  let foldOffset = "";
  for (let page = 1; page <= opts.foldPages; page++) {
    const fold = await getJson(
      "/x/topic/web/details/fold",
      {
        topic_id: opts.topicId,
        from_sort_by: opts.sortBy,
        offset: foldOffset,
      },
      opts.topicId,
    );
    const list = fold.json.data?.topic_card_list || {};
    foldPages.push({ page, ...fold });
    foldOffset = list.offset || "";
    if (!list.has_more) break;
  }
  await writeFile(
    join(opts.outDir, `topic_${opts.topicId}_fold.json`),
    JSON.stringify(foldPages, null, 2),
    "utf8",
  );

  const detail = top.json.data?.top_details?.topic_item || {};
  console.log(`topic ${detail.id}: ${detail.name}`);
  console.log(`view=${detail.view} discuss=${detail.discuss} dynamics=${detail.dynamics} fav=${detail.fav}`);
  console.log(`feed_pages=${feedPages.length} fold_pages=${foldPages.length}`);

  const firstFeed = feedPages[0]?.json.data?.topic_card_list || {};
  console.log(`feed_has_more=${firstFeed.has_more} next_offset=${firstFeed.offset}`);
  for (const [idx, item] of (firstFeed.items || []).slice(0, 5).entries()) {
    const s = summarizeItem(item);
    console.log(
      `[${idx + 1}] ${s.dynamic_id} ${s.dynamic_type} ${s.author} ${s.pub_time} like=${s.like} comment=${s.comment}`,
    );
  }
}

main().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
