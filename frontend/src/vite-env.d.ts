/// <reference types="vite/client" />

/** 前端容器 nginx 运行时下发的配置。
 *  来源：frontend/nginx.conf.template 的 `location = /runtime-config.js`
 *  （docker-entrypoint.sh 用 envsubst 渲染）；读取见 src/utils/runtimeConfig.ts。 */
interface AppRuntimeConfig {
  /** 「人物场景视频」视图内嵌链接（.env 的 PERSON_SCENE_VIDEO_URL）；空 = 未配置。 */
  personSceneVideoUrl?: string;
}

interface Window {
  __APP_CONFIG__?: AppRuntimeConfig;
}
