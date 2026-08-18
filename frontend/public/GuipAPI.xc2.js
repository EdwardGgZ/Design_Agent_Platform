/**
 * GuipAPI.xc2.js — GUIP 统一身份平台前端 SDK 占位文件。
 *
 * 内网环境运行时由 GUIP 平台注入真实实现，该文件为版本占位，
 * 确保 index.html 中的 <script src="/GuipAPI.xc2.js"> 解析不报 404。
 *
 * 真实注入后，window 上会挂载：
 *   - window.getGuwpToken()     → string
 *   - window.getGuipToken()     → string
 *   - window.getGuipToken2()    → string
 *   - window.globalInfo()       → { userInfo: { userId, userCode, userName, loginName, linkedOrgName, ... } }
 *   - window.promise.globalInfo() → Promise<同上>
 *
 * 本项目启动时通过 main.tsx 中的 initGuipUser() 调用这些方法获取用户身份，
 * 若 GUIP API 不可用（外网 / 本地开发），自动降级为默认值。
 */
(function () {
  "use strict";
  // 占位实现：不做任何操作。真实环境由 GUIP 平台注入同名方法覆盖。
})();
