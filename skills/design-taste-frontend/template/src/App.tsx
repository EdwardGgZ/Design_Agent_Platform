/**
 * 模板起始占位页。真正的页面由模型按设计规范整体替换本文件内容。
 */
export default function App() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-white px-6">
      <section className="max-w-xl text-center">
        <p className="text-sm font-medium uppercase tracking-widest text-neutral-400">
          Design Taste Template
        </p>
        <h1 className="mt-4 text-3xl font-semibold tracking-tight text-neutral-900">
          离线前端模板已就绪
        </h1>
        <p className="mt-3 text-base leading-relaxed text-neutral-500">
          Vite 6 · React 18 · TypeScript · Tailwind CSS v4 · Motion · 自托管字体
        </p>
        <p className="mt-6 text-sm text-neutral-400">
          请基于本模板按设计规范重新实现页面内容。
        </p>
      </section>
    </main>
  );
}
