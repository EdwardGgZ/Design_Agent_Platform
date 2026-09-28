// 「人物场景视频」视图（文生视频模块）：顶栏以下的全部内容（会话区 / 历史会话区 /
// 对话区 / 产物预览）整体替换为内嵌链接页面。
//
// 链接由部署侧 .env 的 PERSON_SCENE_VIDEO_URL 配置，经前端容器 nginx 运行时下发
// （window.__APP_CONFIG__，读取见 utils/runtimeConfig）；空值时不渲染空 iframe，
// 改为展示配置缺失提示。
//
// 注：本视图由 ModuleWorkspacePage 条件早返回渲染（keep-alive）——切换视图不释放
// 会话、不中断进行中轮次；离开模块仍由既有卸载逻辑释放会话。

import { getPersonSceneVideoUrl } from '../../utils/runtimeConfig';
import './personSceneVideo.css';

export function PersonSceneVideoView() {
  const url = getPersonSceneVideoUrl();

  if (!url) {
    return (
      <section className="person-scene-page" data-view="person-scene">
        <div className="person-scene-empty" role="status">
          <p className="person-scene-empty-title">人物场景视频暂未配置访问地址</p>
          <p className="person-scene-empty-hint">
            请在项目根目录 .env 中配置 PERSON_SCENE_VIDEO_URL（例如
            http://localhost:3000/），并重启前端容器后生效。
          </p>
        </div>
      </section>
    );
  }

  return (
    <section className="person-scene-page" data-view="person-scene">
      <iframe
        className="person-scene-frame"
        src={url}
        title="人物场景视频"
        allowFullScreen
      />
    </section>
  );
}