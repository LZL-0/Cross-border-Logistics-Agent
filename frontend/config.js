/* 运行时配置 —— 前后端分离时只改这一个文件，不用重新打包。
 *
 * 同域部署（nginx 同域反代静态 + /api）：apiBase 留空
 * 跨域部署（前端在 CDN/静态站，后端在 api.example.com）：填后端根地址，结尾不要带斜杠
 *   apiBase: "https://api.example.com"
 */
window.LOGI_CONFIG = {
  apiBase: "",
  version: "20261201",
};
