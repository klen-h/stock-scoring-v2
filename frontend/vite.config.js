import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'

// ★★ 2026-11-03（自有服务器上线踩到两次，记下来）：
//   ① `base` 原来写死 `/stock-scoring-v2/`（GitHub Pages 部署在子路径下必须如此），
//      而自有服务器把 dist 挂在**站点根** ⇒ 资源变成 `/stock-scoring-v2/assets/x.js`
//      而服务器上文件在 `/assets/x.js` ⇒ 全部 404。
//   ② 改成 `process.env.VITE_BASE` 后**仍然不生效** —— 因为 `vite.config.js`
//      在 **环境变量文件(.env.*) 加载之前**求值，此时 `process.env` 里什么都没有。
//      ⇒ 必须用 `loadEnv(mode, ...)` **自己读**（这是本项目踩过的具体坑，不是理论）。
//
//   用法：
//     GitHub Pages（默认）：  npm run build           → base=/stock-scoring-v2/
//     自有服务器：            npm run build:server    → 读 `.env.server`，base=/、API=/api
export default defineConfig(({ mode }) => {
  // 第三个参数传 '' = 读取**全部**变量（不只是 VITE_ 前缀）；
  // base 需要在 node 侧使用，不受"只有 VITE_ 才会暴露给客户端"的限制。
  const env = loadEnv(mode, process.cwd(), '')

  // ⚠️ 2026-11-04 关于 `build.outDir`：这里**故意不设**。
  //   服务器上要构建到 `dist-build`（宝塔在 `dist` 里放了 `.user.ini`，vite 清空 dist 会
  //   `ENOTDIR` 失败），但试过三种传参方式，只有**直调 CLI** 稳定生效：
  //     ❌ `npm run build:server -- --outDir=dist-build` → 静默无效，产物照样进 dist
  //     ❌ 同上但用空格                       → 被当成 root，报 entry module 找不到
  //     ❌ `VITE_OUT_DIR=... npm run build:server`（config 里读 process.env）
  //        本地 PowerShell 下正常，**服务器 bash 下实测仍走 dist**（原因未定位，不再依赖）
  //     ✅ `node node_modules/vite/bin/vite.js build --mode server --outDir dist-build`
  //   ⇒ 统一由 `deploy.sh` 直调，配置文件保持单一来源（默认 dist），避免两处优先级打架。
  return {
    base: env.VITE_BASE || '/stock-scoring-v2/',
    plugins: [vue()],
    resolve: {
      alias: {
        // 启用 Vue 运行时编译器（支持组件内 inline template 字符串）
        vue: 'vue/dist/vue.esm-bundler.js',
      },
    },
    server: {
      // ★★★ 2026-12-02 实测（用户："localhost:3000/api/... 接口超时"）：
      //   **不写 `host` 时 vite 只监听 `[::1]:3000`（IPv6 回环）**，
      //   浏览器若先走 IPv4 `127.0.0.1:3000` ⇒ **等满超时才 fallback**，
      //   表现就是「接口超时」，而 `curl localhost` 却正常（系统优先解析 IPv6）。
      //   实测：`127.0.0.1:3000` → 000（2s 无响应）；`[::1]:3000` → 302（0.003s）。
      //   ⇒ 显式绑 `0.0.0.0`（IPv4 全卡），浏览器两条栈都能连。
      host: '0.0.0.0',
      port: 3000,
      proxy: {
        '/api': {
          // ★★★ 2026-12-02 实测（同一个 IPv4/IPv6 根因的另一面）：
          //   `target: 'http://localhost:8000'` 在 **Node 17+** 会解析成 `::1`（IPv6），
          //   而后端 `uvicorn --host 0.0.0.0` 只监听 IPv4 ⇒ **代理连接直接卡死**，
          //   浏览器看到的就是 `/api/...` 永远 pending（实测 12s 无响应）。
          //   页面本身是通的（302 0.0015s），只有代理断 —— 极易误判成"后端挂了"。
          //   ⇒ 必须写**明确的 IPv4 地址**。
          target: 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
        // 腾讯行情 CORS 代理（开发环境）
        // /tencent-api/q=sz000001 → https://qt.gtimg.cn/q=sz000001
        '/tencent-api': {
          target: 'https://qt.gtimg.cn',
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/tencent-api/, ''),
        }
      }
    }
  }
})
