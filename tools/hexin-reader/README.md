# 和信投研小程序读取器

通过已登录的微信小程序窗口读取五个栏目。逐条点开可见的“全文”，滚动加载旧内容，按栏目、作者、发布时间和标题去重，原子写入 JSON 断点文件，同时生成案例 CSV。它只读取页面，不发送消息或操作交易。

在 Codex 的 `node_repl` 会话中运行（电脑操作需要 `@oai/sky`）：

```js
const { sky } = await import('@oai/sky')
const { readHexin } = await import('file:///D:/seele/tools/hexin-reader/reader.mjs')
const result = await readHexin({
  sky,
  outputFile: 'D:\\seele\\tools\\hexin-reader\\hexin-posts.json',
  tabs: ['投资锦囊'],
  maxActions: 25,
  onProgress: progress => nodeRepl.write(JSON.stringify(progress)),
})
nodeRepl.write(JSON.stringify(result))
```

`maxActions` 限制一次运行的点击和向下滚动次数。默认每次 25 步，避免单次调用超时。再次运行会读取已有 JSON 并继续合并，也可补读此前未展开的条目。若要从当前滚动位置继续加载更早历史，传入 `rewind: false, currentTab: '股民之家'`，并只指定当前栏目，例如 `tabs: ['股民之家']`。小程序页面文字达到电脑操作接口的 20,000 字上限时，栏目会标记 `accessibility_limit_reached` 并停止，避免继续空转。`complete` 仅表示各栏滚动停止且已读取条目都无“全文”按钮；网页若限制历史可见范围，该标志不能证明服务端全部历史已经取到。`expanded` 表示保存该条时页面没有显示“全文”按钮；图片内容仍需另行处理。工具需在 Codex 的 `node_repl` 中运行，不能作为无人值守的系统定时任务。
