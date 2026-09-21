// 运行时配置读取（前端容器 nginx 下发，见 frontend/nginx.conf.template 的
// `location = /runtime-config.js`）：index.html 以同步脚本引入，先于应用代码
// 执行，故此处直接读取、无需等待或重试；脚本缺失（直连静态服务 / 旧镜像）时
// 回退为空值 —— 消费方（人物场景视频视图）据此展示配置缺失提示。
//
// 链接在部署侧 .env 配置（PERSON_SCENE_VIDEO_URL），改地址后重建/重启前端
// 容器即生效，无需重建镜像、无需重新构建前端产物。

/** 「人物场景视频」视图的内嵌链接；未配置 / 未下发时返回空串。 */
export function getPersonSceneVideoUrl(): string {
  if (typeof window === 'undefined') return '';
  return (window.__APP_CONFIG__?.personSceneVideoUrl ?? '').trim();
}