/**
 * config.js —— 前端运行时配置（普通脚本，必须先于模块脚本加载）
 *
 * 让前端能与后端解耦部署：独立静态部署时把 apiBase 改成后端地址
 * （需后端放开 CORS）；由 nginx 反向代理时保持默认同源路径即可。
 */
window.__APP_CONFIG__ = {
  apiBase: '/api/v1',
};
