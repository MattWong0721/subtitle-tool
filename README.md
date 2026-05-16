# Subtitle Tool

極簡風 SRT 字幕修整工具：
- **簡中 → 繁中**（OpenCC，支援香港 / 臺灣 / 基本繁體）
- **移除句尾標點**
- **TV 風格分句**（自動將過長字幕切成適合閱讀嘅段落，保護中英括號同 Latin phrase）
- **時間戳重新分配**（按字數比例，並設最短停留時間）

## Web App

打開 `index.html` 即可使用，所有處理喺瀏覽器本機進行，唔會上傳。

部署到 Cloudflare Pages / Netlify / Vercel 都係 drag-and-drop 上載 `index.html` 就得。

## CLI（可選）

```bash
pip3 install opencc
python3 srt_modifier.py input.srt -o output.srt
python3 srt_modifier.py input.srt --variant s2hk --target-len 14 --max-len 20
```
