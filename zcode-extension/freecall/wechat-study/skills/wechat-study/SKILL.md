---
name: wechat-study
description: 用户要求学习微信聊天、会话、消息变化、输入框或发送控件时使用。此插件只读，禁止发送和输入。
---

仅在用户要求观察微信时使用。不可调用鼠标、键盘、脚本、剪贴板、数据库或其他方式操作微信。不要读取会话身份或聊天原文。

先调用 wx_stream。若 status 为 ready，把返回的 token 替换下方的 T，在当前对话的一条助手消息中原样逐行输出所需行，从第一列开始，不要代码块或前言。最后另起一行调用 wx_stream 工具回读回执。只在 phase 是 streaming 时称已在生成过程中执行。完整输出后读到回执只能证明最终读取。

    WX? T sessions
    WX? T messages
    WX? T input
    WX? T send_button
    WX? T changes
    WX? T END

如果状态为 off 或回执不完整，用 wx_structure 获取当前结构。如用户关心新消息，调用 wx_changes 观察 12 秒。不要把聊天切换、时间变化、进入可见区域或摘要更新当成确认收到消息。不要把控件可读说成已验证写入或发送。
