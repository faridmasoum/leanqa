# LeanQA web panel

React + TypeScript + Tailwind, built with Vite. The Python server serves the built files from
`src/leanqa/web_dist/`.

```bash
npm install

# Development: proxies /api, /ws, /artifacts, /mcp and /llms.txt to a running LeanQA
# (default http://127.0.0.1:7878; override with LEANQA_API)
npm run dev
LEANQA_API=http://127.0.0.1:7979 npm run dev

# Production build into ../src/leanqa/web_dist (type-checks first)
npm run build
```
