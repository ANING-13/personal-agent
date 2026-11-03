// fetch_record.js —— 拉取网易云听歌记录（总排行 + 近一周），输出 record.json
// 运行：node --env-file=../.env fetch_record.js
const fs = require('fs');
const { user_record } = require('NeteaseCloudMusicApi');

const uid = process.env.NETEASE_UID;
const cookie = `MUSIC_U=${process.env.NETEASE_MUSIC_U}`;

async function fetchOne(type) {
  const r = await user_record({ uid, type, cookie });
  if (r.body.code !== 200) {
    throw new Error(
      `type=${type} 拉取失败: code=${r.body.code} ${JSON.stringify(r.body).slice(0, 300)}`
    );
  }
  return r.body;
}

async function main() {
  // type=0 → allData(历史总排行,最多100条)；type=1 → weekData(最近一周)
  const [all, week] = await Promise.all([fetchOne(0), fetchOne(1)]);

  const out = {
    uid,
    fetchedAt: new Date().toISOString(),
    allData: all.allData || [],
    weekData: week.weekData || [],
  };
  fs.writeFileSync('record.json', JSON.stringify(out, null, 2), 'utf-8');
  console.log(`✅ 成功：总排行 ${out.allData.length} 首，近一周 ${out.weekData.length} 首`);
  console.log(`已保存 record.json（${(JSON.stringify(out).length / 1024).toFixed(1)} KB）\n`);

  console.log('===== 总排行前 5 首（预览字段）=====');
  out.allData.slice(0, 5).forEach((it, i) => {
    const s = it.song;
    const singers = (s.ar || []).map(a => a.name).join('/');
    console.log(`${i + 1}. ${s.name} — ${singers}  播放${it.playCount}次  song.id=${s.id}`);
  });
}

main().catch(e => {
  console.error('❌', e.message);
  process.exit(1);
});
