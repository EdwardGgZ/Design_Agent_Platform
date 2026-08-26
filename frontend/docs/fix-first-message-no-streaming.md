# 修复方案：首轮消息无流式输出（握手竞态 A+B）

> 关联问题：远程部署下，模块对话窗口**第一次**对话后端正常运行，但前端无显示，直至任务结束/报错才弹出消息；**第二次**起正常。
> 根因：首条消息在 WS 握手完成前被提交 → 退化到 REST 阻塞兜底通道（该端点自行消费 `stream_turn` 全部帧，整轮无实时输出）。
> 本文给出详细修改方案（**仅改前端，不落地代码**）。

---

## 0. 设计原则

| 原则 | 说明 |
|---|---|
| 只改前端 | 后端、WS 协议、REST 契约、DB 全不动 |
| REST 兜底保留 | 仅在**真正不可用**（`failed`/`auth_failed`/`session_closed` 等）时降级，不再被握手竞态误触发 |
| 不加硬门控 | 不用 `ws.status === 'ready'` 阻塞提交（见 §3.3 风险论证） |
| 乐观状态必须可回滚 | 排队即 `turnActive=true`，任何失败路径都要回滚，否则输入区永久卡「轮次执行中」 |

**改动文件仅 2 个**：
- `frontend/src/ws/useWebSocket.ts`
- `frontend/src/modules/workspace/ModuleWorkspacePage.tsx`

**`useConversation.ts` 不改** —— 排队分支返回 `true` 后，`if (ws.submit(...)) return true;` 自然短路，REST 兜底不再进入。

---

## 1. 前置查证结论（决定实现细节的三个硬约束）

### ① `onopen` 后立即 submit 是安全的，不必等 `session_ready`

```1006:1010:backend/app/session/supervisor.py
        if live.adapter is None:
            return
        if live.ready:
            yield {"type": "session_ready"}
            return
```

`pump_ready` 在 `live.adapter is None`（spawn 进行中）时**直接返回、不发任何帧**；新建会话首轮极可能命中此路径。因此 flush 若只挂在 `session_ready` 上，首条消息会**永久挂起**（比现状更糟）。

而后端在 `pump_ready` 结束前不进入 receive 循环，submit 帧滞留 socket 缓冲区不丢；`stream_turn` 自带就绪泵兜底（supervisor.py 注释）。

→ **flush 触发点必须是 `onopen`**。

### ② `addUserMessage` 会置 `turnActive: true`

```108:112:frontend/src/store/conversationStore.ts
  addUserMessage: (sid, text) =>
    set((state) =>
      withConversation(state, sid, (conv) => ({
        ...conv,
        turnActive: true,
```

→ 排队后"思考中"立即出现（符合预期），但所有失败路径必须显式 `setTurnActive(sid, false)`。

### ③ StrictMode 开启 —— 朴素实现的致命陷阱

```26:30:frontend/src/main.tsx
  createRoot(container).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
```

开发态 effect 双挂载顺序为 `mount → cleanup → mount`。首轮排队恰好发生在 mount 那一刻，而现状 cleanup 会清空 pending：

```411:413:frontend/src/ws/useWebSocket.ts
      clientRef.current = null;
      pendingTextRef.current = null;
      useWsStore.getState().setStatus(sid, 'idle');
```

若沿用此写法，开发态首条消息会被第一次 cleanup 丢弃 → 永久丢失。

→ **对策：pending 携带 `sid`；cleanup 不再清 pending；改由 effect 入口清理"异会话遗留 pending"**（既跨 StrictMode remount 存活，又绝不跨会话错发）。

---

## 2. 方案 A：`useWebSocket.ts` 增加「未 OPEN 排队 → onopen 补发」

### A1. 扩展 pending 结构（替换 119-120 行）

现状：

```119:120:frontend/src/ws/useWebSocket.ts
  /** 无操作驱逐后提交唤醒：暂存消息，session_ready 帧到达后补发（rehydrate 完成前连接静默）。 */
  const pendingTextRef = useRef<{ text: string; permissionMode?: string; files?: string[] } | null>(null);
```

改为（并在文件顶部 `UseWebSocketResult` 之前新增局部接口）：

```ts
/** 待补发消息。两类触发时机不同，靠 waitReady 区分。 */
interface PendingSubmit {
  /** 归属会话：StrictMode 双挂载时 pending 需跨 remount 存活，故必须带 sid 防跨会话错发。 */
  sid: string;
  text: string;
  permissionMode?: string;
  files?: string[];
  /**
   * true  = 无操作驱逐唤醒：rehydrate 期间连接静默，须等 session_ready 帧；
   * false = 握手竞态（首条消息即建会话）：onopen 即补发
   *         —— 后端 pump_ready 结束前不读 submit 帧，帧滞留缓冲区不丢；
   *            且 pump_ready 在 adapter 未挂载时不发 session_ready，不能等它。
   */
  waitReady: boolean;
}
```

```ts
  const pendingTextRef = useRef<PendingSubmit | null>(null);
```

### A2. effect 入口清理异会话遗留（插入 126 行 `const sid = sessionId;` 之后）

```ts
    // StrictMode 双挂载 / 切会话：cleanup 不再清 pending（否则首轮排队被丢弃），
    // 改在此处清理不属于当前会话的遗留项，并回滚它的乐观 turnActive。
    const stale = pendingTextRef.current;
    if (stale && stale.sid !== sid) {
      pendingTextRef.current = null;
      useConversationStore.getState().setTurnActive(stale.sid, false);
      useConversationStore
        .getState()
        .addSystemMessage(stale.sid, 'error', '已切换会话，消息未发送，请重试');
    }
```

### A3. 新增两个 effect 内工具函数（插入 `streamBuffer` 之后、`handleFrame` 之前）

注意声明顺序：`discardPending` 必须在 `flushPending` 之前（箭头函数不提升）。

```ts
    /** 丢弃暂存消息并回滚 submit 时的乐观 turnActive（否则输入区卡在「轮次执行中」）。 */
    const discardPending = (message: string, pending = pendingTextRef.current) => {
      if (!pending) return;
      pendingTextRef.current = null;
      const conv = useConversationStore.getState();
      conv.setTurnActive(pending.sid, false);
      conv.addSystemMessage(pending.sid, 'error', message);
    };

    /** 补发暂存消息（幂等）。open 触发只发握手竞态类，session_ready 触发两类都发（兜底）。 */
    const flushPending = (trigger: 'open' | 'session_ready') => {
      const pending = pendingTextRef.current;
      if (!pending) return;
      if (pending.sid !== sid) return;              // 异会话由 A2 清理，此处只跳过
      if (pending.waitReady && trigger !== 'session_ready') return;
      pendingTextRef.current = null;
      const ok =
        clientRef.current?.submit(pending.text, pending.permissionMode, pending.files) ?? false;
      if (!ok) discardPending('消息未发送，请重试', pending);
    };
```

### A4. `session_ready` 分支收敛为函数调用（替换 153-159 行）

现状：

```153:159:frontend/src/ws/useWebSocket.ts
          // 无操作驱逐唤醒：就绪后补发暂存消息（后端 pump_ready 转发本帧
          // 即容器已就绪；期间直发 submit 会被排队到就绪后才处理）
          const pending = pendingTextRef.current;
          if (pending) {
            pendingTextRef.current = null;
            clientRef.current?.submit(pending.text, pending.permissionMode, pending.files);
          }
```

→ `flushPending('session_ready');`（行为不变，仅去重；同时获得 sid 校验与失败回滚）

### A5. `onopen` 补发（在 `nextStatus === 'ready'` 分支末尾，315-325 行内）

```ts
      } else if (nextStatus === 'ready') {
        if (wasReconnectingRef.current) { /* …recovered toast 原样保留… */ }
        // 握手竞态修复：CONNECTING/RECONNECTING 期间排队的消息在此补发，
        // 首轮不再退化到 REST 阻塞兜底（该端点整轮零实时输出）。
        flushPending('open');
      }
```

### A6. 失败路径统一丢弃 + 回滚（改 326-335 行，并在 347 行 if 链前新增终态处理）

`'failed'` 分支现状**只加错误消息、不回滚 turnActive**（既存缺陷，同一 bug 家族）：

```ts
      } else if (nextStatus === 'failed') {
        useUiStore.getState().dismissToast('ws-reconnect');
        const pending = pendingTextRef.current;
        if (pending) {
          discardPending(
            pending.waitReady
              ? '会话唤醒失败，消息未发送，请重试'
              : '连接失败，消息未发送，请重试',
            pending,
          );
        }
      }
```

在 347 行 `if (nextStatus === 'auth_failed')` 这条 if 链之前插入：

```ts
      // 连接进入终态：排队消息不可能再发出，立即丢弃并回滚乐观 turnActive。
      if (
        nextStatus === 'auth_failed' ||
        nextStatus === 'session_closed' ||
        nextStatus === 'session_not_found' ||
        nextStatus === 'quota_exceeded'
      ) {
        discardPending('连接已终止，消息未发送，请重试');
      }
```

### A7. cleanup 删掉清 pending 一行（412 行）

```ts
      streamBuffer.dispose();
      client.dispose();
      clientRef.current = null;
      // 注意：不清 pendingTextRef —— StrictMode 双挂载 cleanup 会误丢首轮排队消息；
      // 跨会话遗留由 effect 入口（A2）按 sid 清理。
      useWsStore.getState().setStatus(sid, 'idle');
```

### A8. `submit` 增加排队分支（替换 417-438 行）

```ts
  const submit = useCallback(
    (text: string, permissionMode?: string, files?: string[]): boolean => {
      if (!sessionId) return false;
      const conv = useConversationStore.getState();
      const status = useWsStore.getState().status[sessionId];
      // 无操作驱逐冻结态：提交即唤醒（原逻辑不变，仅补 sid/waitReady 字段）
      if (status === 'evicted') {
        pendingTextRef.current = { sid: sessionId, text, permissionMode, files, waitReady: true };
        clientRef.current?.wake();
        conv.addUserMessage(sessionId, text);
        conv.pushInputHistory(sessionId, text);
        return true;
      }
      if (clientRef.current?.submit(text, permissionMode, files)) {
        conv.addUserMessage(sessionId, text);
        conv.pushInputHistory(sessionId, text);
        return true;
      }
      // 握手竞态：client 已 connect() 但 socket 仍 CONNECTING（远程 RTT 下必然），
      // 直发失败。此处排队待 onopen 补发，而非退化到 REST 阻塞兜底
      // （REST 端点自行消费 stream_turn 全部帧，整轮无 delta/tool/thinking 输出）。
      if (clientRef.current && (status === 'connecting' || status === 'reconnecting')) {
        pendingTextRef.current = { sid: sessionId, text, permissionMode, files, waitReady: false };
        conv.addUserMessage(sessionId, text);
        conv.pushInputHistory(sessionId, text);
        return true;
      }
      return false;   // idle(未建连) / failed / 终态 → 交给 useConversation 的 REST 兜底
    },
    [sessionId],
  );
```

判定依据：`client.connect()` 内 `this.opts.onStatus('connecting', …)`（WebSocketClient.ts:75）是**同步**调用，因此 pendingFirst effect 执行时 `wsStore.status` 必为 `'connecting'`、`clientRef.current` 必非 null —— 排队分支稳定命中。`clientRef.current` 非空判定同时排除了 `canConnect=false`（压根不建连）导致的永久挂起。

### A9.（建议纳入）排队期间点「中断」应能撤销（替换 440-442 行）

排队期间 `turnActive=true`，InputBar 显示「中断」按钮，而 `client.interrupt()` 非 OPEN 必返回 false → 按钮点了没反应。

```ts
  const interrupt = useCallback((): boolean => {
    const pending = pendingTextRef.current;
    // 排队中（连接未就绪）点中断：本地撤销，避免消息在连上后才意外发出
    if (pending && !pending.waitReady && pending.sid === sessionId) {
      pendingTextRef.current = null;
      const conv = useConversationStore.getState();
      conv.setTurnActive(pending.sid, false);
      conv.addSystemMessage(pending.sid, 'info', '已取消发送（连接尚未就绪）');
      return true;
    }
    return clientRef.current?.interrupt() ?? false;
  }, [sessionId]);
```

⚠ `interrupt` 新增 `sessionId` 依赖 → `useMemo` 依赖数组（487 行）无需改（已含 `interrupt`），但 `useConversation` 的 `ws` 引用会随 sessionId 变化而变，行为与现有 `submit`/`approve` 一致，无新增重渲染风险。

---

## 3. 方案 B：`ModuleWorkspacePage.tsx` 修失效守卫

### B1. 提取 `convSid`（替换 268-269 行）

现状：

```268:269:frontend/src/modules/workspace/ModuleWorkspacePage.tsx
  const history = useTurnHistory(session ? currentId : null);
  const conversation = useConversation(session && history.hydrated ? currentId : null);
```

```ts
  const history = useTurnHistory(session ? currentId : null);
  const convSid = session && history.hydrated ? currentId : null;
  const conversation = useConversation(convSid);
```

### B2. 用 `convSid` 替换失效守卫（替换 284 行，并扩 deps）

现状：

```284:289:frontend/src/modules/workspace/ModuleWorkspacePage.tsx
    if (!conversation) return;
    if (pendingFirstRef.current === pendingFirst) return;
    pendingFirstRef.current = pendingFirst;
    setPendingFirst(null);
    conversation.submit(pendingFirst.text);
  }, [pendingFirst, currentId, conversation]);
```

```ts
    // useConversation 恒返回 useMemo 对象、永不为 null —— 旧的 `!conversation`
    // 守卫从未生效，注释所述「历史/WS 未就绪时保留待提交文本」实际未实现。
    // 改用 convSid 判定：未 hydrate 时保留 pendingFirst，hydrated 翻转后
    // 本 effect 由 convSid 依赖重入并自动提交（不清 state、不设 ref）。
    if (convSid !== pendingFirst.sid) return;
    if (pendingFirstRef.current === pendingFirst) return;
    pendingFirstRef.current = pendingFirst;
    setPendingFirst(null);
    conversation.submit(pendingFirst.text);
  }, [pendingFirst, currentId, convSid, conversation]);
```

防重入不变：未就绪时提前 return 且**不设** `pendingFirstRef`，真正提交那一刻才设 ref + 清 state，对象同一性守卫仍防住 zustand 打断批处理导致的重复提交。

### B3. 明确**不**加 `ws.status === 'ready'` 硬门控（论证）

| 若加硬门控 | 后果 |
|---|---|
| `canConnect=false`（终态/`resumable=false`） | 永不 `ready` → 首条消息永久挂起，且无任何提示 |
| 重连耗尽 `failed` | 同上，且 REST 兜底也被绕过 |
| A 已实现排队 | 门控功能重叠，纯冗余 |

结论：B 只做"守卫语义修正"，可用性由 A 的排队 + 失败回滚保证。若仍想要门控，唯一安全形态是"软门控 + 超时回退 REST"，复杂度不划算，建议不做。

---

## 4. 改动后行为矩阵

| 场景 | 现状 | 改后 |
|---|---|---|
| 首条消息（远程，RTT 高） | REST 阻塞：全程无输出 → 结束/报错才一次性弹出；且 `busy` 帧清掉「思考中」 | 排队 → onopen 补发 → 用户消息 + 「思考中」立即显示 → delta/tool 全程流式 |
| 第二条及后续 | 正常 | 不变 |
| 老会话恢复（`turn_count>0`）+ 首条待提交 | 守卫失效，hydrate 未完成即提交 | 保留待提交，hydrated 后自动提交 |
| 排队期间连接失败 | —— | 丢弃 + 回滚 `turnActive` + 「连接失败，消息未发送，请重试」 |
| 排队期间切会话 | —— | 由 A2 按 sid 清理 + 回滚旧会话 turnActive |
| 驱逐唤醒（`evicted`） | 等 `session_ready` 补发 | 不变（`waitReady=true`），额外获得失败回滚 |
| WS 彻底不可用（`failed`） | REST 兜底 | REST 兜底（保留） |
| 开发态 StrictMode 双挂载 | 不涉及 | pending 跨 remount 存活，不丢消息 |

---

## 5. 可选加固（本次建议 defer，仅登记）

- **C1**：REST 兜底触发时补一条 info「实时通道不可用，已用兼容模式提交，本轮无实时输出」，避免"静默无输出"再次被当成 bug。低成本，可顺带做。
- **D1**：`busy` 帧防御 —— 后端 `pump_ready` 见 `live.busy` 就发 `busy`（supervisor.py:1003-1005），前端无条件 `setTurnActive(false)`（useWebSocket.ts:229-234）。A 落地后此路径几乎不再触发，但若要彻底防御，需在 store 增设「REST 轮次进行中」标记后条件跳过。会扩大状态面，建议单独变更。

---

## 6. 验证步骤（遵守"测试在容器内"）

**① 改前先复现（确认判断成立）**
DevTools → Network 节流 `Slow 3G` → 模块页首条消息 → 应观察到 `POST /v1/sessions/{sid}/turns`（pending 数十秒）+ WS 收到 `busy` 帧。这是 root cause 的直接证据。

**② 类型/构建校验**（前端为容器外构建模式，`frontend/Dockerfile` 仅封 nginx）
```bash
docker run --rm -v /root/projects/Design_Agent_Platform/frontend:/app -w /app node:20-alpine npm run build
```
（`npm run build` = `tsc -b && vite build`，类型错误会直接失败）

**③ 容器内冒烟**（docker-compose 起 backend + 前端镜像 + 网关，浏览器实测）
- 首条消息：Network **无** `POST …/turns`，只有 WS frames；「思考中」立即出现；delta 增量可见 ✅
- 第二条消息：行为不变 ✅
- `Slow 3G` + 首条消息：同样流式 ✅
- 停掉 backend 后发首条消息：出现「连接失败，消息未发送，请重试」且输入框恢复可用（不卡「轮次执行中」）✅
- 排队期间点「中断」：提示「已取消发送」，连上后不会再发出该消息 ✅
- 开发态（`npm run dev`，StrictMode 生效）首条消息：不丢失 ✅

## 7. 回滚

改动集中在 2 个前端文件，无后端/协议/DB/持久化状态结构变更 → `git revert` 单个 commit 即可完全回滚。

---

## 落地清单（确认后执行）

- [ ] A1 扩展 `pendingTextRef` 为 `PendingSubmit`（带 `sid` / `waitReady`）
- [ ] A2 effect 入口清理异会话遗留 pending + 回滚 turnActive
- [ ] A3 新增 `discardPending` / `flushPending`
- [ ] A4 `session_ready` 分支改调 `flushPending('session_ready')`
- [ ] A5 `onopen`（`ready`）分支调用 `flushPending('open')`
- [ ] A6 `failed` 分支 + 终态链统一 `discardPending` + 回滚
- [ ] A7 cleanup 删除清 pending 一行
- [ ] A8 `submit` 新增排队分支（waitReady=false）
- [ ] A9 `interrupt` 支持排队撤销（建议纳入）
- [ ] B1 提取 `convSid`
- [ ] B2 用 `convSid` 替换失效守卫 + 扩 deps
- [ ] 构建校验（`node:20-alpine` 容器内 `npm run build`）
- [ ] 容器内冒烟测试（见 §6）
