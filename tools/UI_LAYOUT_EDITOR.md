# Gyromancy UI 布局编辑器

## 启动和保存

在资源管理器中双击 `tools/start-ui-layout-editor.bat` 即可启动。脚本会打开一个服务窗口并自动打开浏览器；编辑期间保持服务窗口开启，关闭该窗口会结束本地服务进程。

启动器依次尝试 Python Launcher（`py -3`）、PATH 中的 `python`，以及 Codex Desktop 自带的 Python。若都不可用，请安装 Python 3 后重试。也可以在项目根目录手动运行：

```powershell
py -3 tools/ui-layout-editor-server.py
```

如果 Python Launcher 不在 PATH 中，使用 `python tools/ui-layout-editor-server.py`。手动启动时，关闭运行服务的终端窗口同样会结束进程。

脚本会启动仅监听 `127.0.0.1` 的本地服务并打开浏览器。编辑器打开后会自动索引 `src/main/resources/assets/gyromancy/ui/layouts/` 下的布局 JSON。选择 Screen 后即可编辑，不需要手动选文件。

点击 **Save layout** 会把当前布局直接写回对应的 `<screen-id>.json`。服务只允许访问该资源目录中的既有 JSON 文件；布局 ID 不能改成其他文件名。保存后重新构建并重启客户端，游戏才会读取更新后的资源。

在画布上选中元素后按 **Ctrl+Z** 撤销、**Ctrl+Shift+Z** 或 **Ctrl+Y** 重做。一次画布拖动作为一个历史步骤；属性、增删元素和应用 metrics 也会分别记录。输入框获得焦点时，Ctrl+Z 保留浏览器对输入文本的原生撤销行为。保存后继续编辑仍可撤销；撤销不会改写磁盘文件，需再次点击 **Save layout** 才会保存撤销后的状态。

传入 `--no-browser` 可只启动服务并在终端显示地址；传入 `--port 8766` 可使用另一个本机端口。

## 预览

编辑器会从项目的 `assets/gyromancy/lang/` 加载实际翻译，并合并对应 Minecraft 语言资源；顶部语言菜单可切换英文和简体中文。Minecraft 界面贴图从当前 `minecraft_version` 对应的 Gradle 客户端缓存读取，模组贴图从项目资源目录读取。按钮、物品槽、快捷栏和布局明确指定的贴图使用这些资源绘制；贴图缺失时会在元素上显示资源名，便于发现路径问题。

画布类 Screen 的预览会模拟游戏中的自适应视口、画布内容和工具栏位置。将 **GUI px** 设置为当前游戏逻辑 GUI 宽高；将 **Content** 设置为正在编辑画布的物理宽高比；需要检查展开背包时勾选 **Expanded inventory**。Wand Screen 使用固定容器尺寸。

布局中的静态文本使用实际翻译键；运行时动态文本以当前预览参数示例化。法杖 3D 模型和运行时画布内容依赖游戏状态，编辑器会在对应命名区域标出占位预览。编辑器以 Minecraft 逻辑 GUI 像素显示布局；游戏内仍需最终确认自定义渲染效果。

## JSON 结构

- `id` 是布局/Screen 名称；`designWidth` 和 `designHeight` 是编辑器预览的逻辑 GUI 像素尺寸。
- `metrics` 保存 Java 自适应布局使用的数值，例如最小边距和标签预留空间。
- `elements` 中每个元素都要有唯一 `id`、`type`、位置和正尺寸。位置使用逻辑 GUI 像素。
- `anchor` 支持 `top_left`、`top_center`、`top_right`、`center_left`、`center`、`center_right`、`bottom_left`、`bottom_center` 和 `bottom_right`。`x`、`y` 是相对锚点的偏移。
- `parent` 将元素放在命名父元素的坐标系内。按钮通常以工具栏 `panel` 为父元素，画布标签通常以 `canvas.viewport` 为父元素。
- `group` 是不绘制的命名坐标原点，可用于组织相对容器原点定位的元素。`canvas_editor` 和 `rune_carving` 用 `inventory.slot_origin` 让编辑器预览与菜单槽位共享坐标系。
- 标准类型包括 `button`、`label`、`sprite`、`panel`、`region`、`slot` 和 `slot_grid`。`slot_grid` 额外使用 `columns`、`rows`、`stepX` 和 `stepY`。
- 玩家背包槽位数量由 Minecraft 固定；`wand`、`canvas_editor` 和 `rune_carving` 的玩家网格必须保持主背包 9×3、快捷栏 9×1。可视化编辑位置、单元尺寸和步距。
- `text` 可填翻译键；`literal:` 前缀用于按钮的字面文本。`sprite` 与 `color` 是可选预览/渲染属性。

`wand`、`canvas_editor`、`rune_carving` 和 `stamp_carving` 四份布局位于 `src/main/resources/assets/gyromancy/ui/layouts/`。自定义画布笔划、符文输入、手杖模型等逻辑仍由 Java 绘制；代码通过 `canvas.viewport`、`wand.preview` 等命名元素读取它们的区域。

## Java 控件绑定

控件使用稳定的类型化键注册和查找，回调保留在 Java：

```java
private static final UiKey<Button> UNDO = UiKey.button("undo");

Button undoButton = addRenderableWidget(
        ui.addButton(UNDO, button -> undo()));
// 后续也可以通过键取回已注册控件：
Button sameButton = ui.require(UNDO);
```

键 ID 必须对应 JSON 元素 ID，元素类型需匹配键声明。布局加载时会检查 ID、尺寸、锚点和父元素；查找或类型错误会带上布局名与控件 ID。
