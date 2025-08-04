import asyncio
import datetime
import json
import queue
import time
import threading
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Union
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

app = FastAPI()
yuanbao_service = None


class CreateNodeRequest(BaseModel):
    enable_thinking: bool = False


class CreateNodeResponse(BaseModel):
    node_id: str
    node_name: str


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[ChatMessage]
    stream: bool = False
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    response_format: Optional[Dict] = None


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: List[Dict]
    usage: Dict


def init_group_urls():
    que = queue.Queue(maxsize=3)

    url_list = [
        "https://yuanbao.tencent.com/project/114fb4909b004e61b8476527cc10564c"
    ]
    for url in url_list:
        que.put(url)
    return que


import numpy as np


def generate_cooling_time():
    """
    生成一个40-200s的随机冷却时间
    """
    values = np.concatenate([
        np.linspace(40, 80, 10),
        np.linspace(81, 149, 5),
        np.linspace(150, 200, 12)
    ])

    weights = np.concatenate([
        np.linspace(1.0, 0.5, 10),
        np.ones(5) * 0.2,
        np.linspace(0.6, 1.5, 12)
    ])

    weights /= weights.sum()

    return np.random.choice(values, p=weights)


def init_state_file():
    file_path = Path("./chromium_profile/state.json")

    file_path.parent.mkdir(parents=True, exist_ok=True)

    if not file_path.exists():
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump({}, f, indent=2)
        print(f"创建了空JSON文件: {file_path}")

    return file_path

class aPage:
    def __init__(self, idx, page, group_url, enable_thinking):
        self.__idx = idx  # 模型id
        self.__generation_num = 0  # 当前会话问答次数
        self.__page = page
        self.__awake = True
        self.__model_name = f"yuanbao_{idx}"  # 模型名称
        self.__session_num = 0  # 生成的会话数量
        self.__group_url = group_url  # 组url
        self.__enable_thinking = enable_thinking  # 是否启用思考
        self.limit_num = 12  # 每12次对话进行一次冷却
        self.lock = asyncio.Lock()

    def get_think_status(self):
        return self.__enable_thinking

    def set_session_num(self, session_num):
        self.__session_num = session_num

    def get_url(self):
        return self.__group_url

    def get_session_num(self):
        return self.__session_num

    def add_session_num(self):
        self.__session_num += 1

    def clear_session_num(self):
        self.__session_num = 0

    def add_generation_num(self):
        self.__generation_num += 1

    def clear_num(self):
        self.__generation_num = 0

    def get_num(self):
        return self.__generation_num

    def get_idx(self):
        return self.__idx

    async def destroy(self):
        self.__awake = False
        try:
            await self.__page.close()
        except Exception as e:
            print(f"关闭页面时出错: {e}")

    def get_status(self):
        return self.__awake

    def get_page(self):
        return self.__page

    def get_model_name(self):
        return self.__model_name


class YuanbaoSpiderServer:
    def __init__(self):
        self.yuanbao_url = "https://yuanbao.tencent.com"
        self.group_urls = init_group_urls()
        self.playwright = None
        self.max_session_num = 3
        self.max_generation_num = 5
        self.browser = None
        self.context = None
        self.page_list = []
        self.node_map = {}
        self.is_running = False
        self.clipboard_lock = asyncio.Lock()

    async def initialize(self):
        """异步初始化浏览器"""
        self.playwright = await async_playwright().start()

        self.browser = await self.playwright.chromium.launch(
            headless=False,
            args=["--start-maximized"],
            devtools=False,
            ignore_default_args=["--enable-automation"]
        )

        init_state_file()

        self.context = await self.browser.new_context(
            viewport=None,
            timezone_id="Asia/Shanghai",
            locale="zh-CN",
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            storage_state="./chromium_profile/state.json",
            permissions=["clipboard-read", "clipboard-write"],
            no_viewport=True
        )

        await self.context.grant_permissions(['clipboard-write', 'clipboard-read'])

        await self.__login_to_yuanbao()
        self.is_running = True

    async def __login_to_yuanbao(self):
        page = await self.context.new_page()
        try:
            while 1:
                await page.goto(self.yuanbao_url)
                await asyncio.sleep(4)
                button = page.get_by_role("button", name="登录")
                if not await button.is_visible():
                    raise Exception("使用cookie登录")
                print("需要登录，请手动操作...")
                try:
                    await button.click(timeout=4000)
                    await asyncio.sleep(2)
                    await page.wait_for_event('load', timeout=70000)
                    print("登陆成功")
                    await asyncio.sleep(4)

                    await self.context.storage_state(path="./chromium_profile/state.json")
                    self.context = await self.browser.new_context(
                        viewport=None,
                        timezone_id="Asia/Shanghai",
                        locale="zh-CN",
                        user_agent="Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:141.0) Gecko/20100101 Firefox/141.0",
                        storage_state="./chromium_profile/state.json"
                    )
                    break
                except PlaywrightTimeoutError as e:
                    print("登录超时,重新进入页面")

        except Exception as e:
            print(f"{e}")
        finally:
            await page.close()

    async def __check_model(self, page):
        try:
            button_locator = page.locator('[dt-button-id="deep_think"]')
            if await button_locator.count() == 0:
                raise Exception("未找到按钮元素")

            model_id = await button_locator.get_attribute('dt-model-id')
            print(f"检测到的模型ID: {model_id}")

            if model_id == "deep_seek":
                return True
            elif model_id == "deep_seek_v3":
                return False
            else:
                return False
        except Exception as e:
            print(f"检测模型出错: {str(e)}")
            return False

    async def __enable_thinking(self, apage):
        while True:
            try:
                if apage.get_think_status() == await self.__check_model(apage.get_page()):
                    break

                await apage.get_page().locator(f"css=.t-button__text >> text=深度思考").click()
                await asyncio.sleep(1)
            except Exception as e:
                print(f"启用深度思考失败: {e}")
                break

    async def __get_session_count(self, page):
        """通过 'yb-project-chat-item__container' 类名统计会话数量"""
        try:
            # 使用新的类名查找所有会话容器
            session_items = page.locator(".yb-project-chat-item__container")
            await asyncio.sleep(0.5)  # 稍等让页面渲染完成
            return await session_items.count()
        except Exception as e:
            print(f"获取会话数量失败: {e}")
            return 0

    async def __clear_group(self, page):
        """清空组内所有对话"""
        if await self.__get_session_count(page) == 0:
            return True

        try:

            await page.locator('div[class*="projectHeader-right-more"] >> span[class*="ic_ellipsis"]').click(
                timeout=3000)
            await asyncio.sleep(1)

            await page.locator('.t-dropdown__item-text:has-text("批量管理")').click(timeout=3000)
            await asyncio.sleep(1)

            checkbox = page.locator('.t-checkbox', has_text="已选").first
            await checkbox.wait_for(timeout=3000)
            await checkbox.click(delay=300)
            await asyncio.sleep(1)

            await page.locator('button.index_actionsBtn__YIEO1.index_delete__-D5IO').click(timeout=3000)
            await asyncio.sleep(1)

            await page.locator('.t-dialog__footer button.t-button--theme-danger').click(timeout=3000)
            await asyncio.sleep(3)

            session_count = await self.__get_session_count(page)
            print(f"清空后会话数量: {session_count}")
            return session_count == 0
        except PlaywrightTimeoutError as e:
            print(f"清除群组超时: {e}")
            return False
        except Exception as e:
            print(f"清除群组出错: {e}")
            return False

    async def __toggle_expand_button(self, page):
        try:
            expanded_button = page.locator('span.t-button__suffix span.icon-arrow-right.rotate')
            if await expanded_button.count() > 0 and await expanded_button.first.is_visible():
                button = expanded_button.locator('xpath=ancestor::button[1]')
                await button.click(delay=200)
                return True
            return False
        except Exception as e:
            print(f"切换按钮失败: {str(e)}")
            return False

    async def __waiting_for_group_page(self, apage):
        page = apage.get_page()
        await page.goto(apage.get_url())
        await page.wait_for_selector(
            selector=".t-button__text:has-text('新建组内对话')",
            state="visible",
            timeout=15000
        )

        print(apage.get_idx() + apage.get_think_status())

    async def create_new_node(self, enable_thinking: bool = False):
        """创建新节点并返回模型名称"""
        print("创建新节点...")
        page = await self.context.new_page()

        new_idx = len(self.page_list)
        apage = aPage(idx=new_idx, page=page, group_url=self.group_urls.get(), enable_thinking=enable_thinking)
        await self.__waiting_for_group_page(apage)
        apage.set_session_num(await self.__get_session_count(apage.get_page()))
        print(f"当前总会话数{await self.__get_session_count(apage.get_page())}")
        if (apage.get_session_num()) > self.max_session_num:
            await self.__clear_group(apage.get_page())
            apage.clear_session_num()
        self.page_list.append(apage)
        model_name = apage.get_model_name()
        self.node_map[model_name] = apage

        print(f"创建新节点成功: {model_name}")
        return model_name

    async def __model_sleep(self, apage):
        cd = generate_cooling_time()
        print(f"模型 {apage.get_model_name()} 进入冷却,时长{cd}s")
        await asyncio.sleep(cd)
        print(f"模型 {apage.get_model_name()} 冷却完成")

    async def process_query(self, model_name: str, messages: List[Dict]) -> str:
        """处理查询并返回响应"""
        if model_name not in self.node_map:
            raise HTTPException(status_code=404, detail="Model not found")

        apage = self.node_map[model_name]
        if apage.get_num() >= self.max_generation_num:
            print(f"模型 {apage.get_model_name()} 达到最大使用次数")
            apage.clear_num()
            apage.add_session_num()
            await self.__waiting_for_group_page(apage)
            if apage.get_session_num() >= self.max_session_num:
                await self.__clear_group(apage.get_page())
                apage.clear_session_num()
                await self.__model_sleep(apage)

        if apage.get_num() % apage.limit_num == 0 and apage.get_num() > 0:
            await self.__model_sleep(apage)

        if not apage.get_status():
            raise HTTPException(status_code=410, detail="Model has been destroyed")

        user_messages = [msg for msg in messages if msg['role'] == 'user']
        if not user_messages:
            raise HTTPException(status_code=400, detail="No user message found")

        question = user_messages[-1]['content']

        async with apage.lock:
            return await self.__begin(apage, question)

    async def __read_clipboard(self, page) -> str:
        """使用Playwright读取剪贴板内容"""

        try:
            print("API读取剪贴板")
            return await page.evaluate("async () => navigator.clipboard.readText()")
        except Exception as e1:
            print(f"直接读取剪贴板失败，尝试备用方法: {str(e1)}")

            try:
                return await page.evaluate("""async () => {
                    const el = document.createElement('textarea');
                    document.body.appendChild(el);
                    el.focus();
                    const result = document.execCommand('paste');
                    const text = el.value;
                    document.body.removeChild(el);
                    return text;
                }""")
            except Exception as e2:
                print(f"备用方法读取剪贴板失败: {str(e2)}")

                return await page.evaluate("() => navigator.clipboard.readText().catch(e => '')")

    async def __begin(self, apage, question) -> str:
        """输入问题，发送并获取回答文本"""
        import pyperclip
        page = apage.get_page()

        try:

            editor = page.locator('div.ql-editor[contenteditable="true"]')
            await editor.wait_for(timeout=15000)
            await editor.click(click_count=3)
            await page.keyboard.press('Backspace')
            await editor.fill(question)

            button = page.locator('.style__send-btn___ZsLmU')
            await button.wait_for(state="visible", timeout=10000)
            await button.click()
            await asyncio.sleep(3)

            target_count = apage.get_num() + 1

            try:
                if await apage.get_page().wait_for_selector("text=超过文字输入上限", timeout=4000, state="visible"):
                    print("检测到文字输入上限警告，点击截断按钮")

                    truncate_button = page.locator('a.style__send-btn___ZsLmU')
                    await truncate_button.wait_for(timeout=3000)
                    await truncate_button.click()
                    await asyncio.sleep(5)
                    apage.add_generation_num()
                    return ""

            except:

                await page.wait_for_function(
                    """([selector, target]) => {
                        const buttons = document.querySelectorAll(selector);
                        return buttons.length >= target;
                    }""",
                    arg=[".agent-chat__toolbar__copy__icon", target_count],
                    timeout=900000
                )

                last_button = page.locator(".agent-chat__toolbar__copy__icon").last
                await last_button.wait_for(timeout=15000)
                apage.add_generation_num()

                async with self.clipboard_lock:
                    await last_button.click()
                    await asyncio.sleep(0.5)

                    for _ in range(3):
                        clipboard_content = await self.__read_clipboard(page)
                        if clipboard_content and clipboard_content.strip():
                            return clipboard_content
                        await asyncio.sleep(0.3)
                    return ""

        except PlaywrightTimeoutError:
            print("等待响应超时")
            raise HTTPException(status_code=504, detail="Model response timeout")
        except Exception as e:
            print(f"处理请求出错: {str(e)}")
            raise HTTPException(status_code=500, detail=str(e))
        finally:
            print(
                f"模型 {apage.get_model_name()} 当前回答次数:{apage.get_num()} 单会话上限{self.max_generation_num} 总会话数量{apage.get_session_num()}")
            await asyncio.sleep(5)


@app.post("/nodes", response_model=CreateNodeResponse)
async def create_node(request: CreateNodeRequest):
    """
    curl -X POST "http://localhost:3450/nodes" \
      -H "Content-Type: application/json" \
      -d '{"enable_thinking": false}'

    mineru-sglang-server --port 30000 --mem-fraction-static 0.7 --enable-torch-compile
    """
    global yuanbao_service
    if not yuanbao_service or not yuanbao_service.is_running:
        raise HTTPException(status_code=503, detail="Service not initialized")

    node_name = await yuanbao_service.create_new_node(enable_thinking=request.enable_thinking)
    return CreateNodeResponse(node_id=node_name, node_name=node_name)


@app.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(request: ChatCompletionRequest):
    global yuanbao_service
    if not yuanbao_service or not yuanbao_service.is_running:
        raise HTTPException(status_code=503, detail="Service not initialized")

    if request.stream:
        raise HTTPException(status_code=501, detail="Streaming not supported yet")

    messages = [msg.dict() for msg in request.messages]
    response_text = await yuanbao_service.process_query(request.model, messages)

    return ChatCompletionResponse(
        id=str(uuid.uuid4()),
        created=int(time.time()),
        model=request.model,
        choices=[{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": response_text
            },
            "finish_reason": "stop"
        }],
        usage={
            "prompt_tokens": len(request.messages[-1].content),
            "completion_tokens": len(response_text),
            "total_tokens": len(request.messages[-1].content) + len(response_text)
        }
    )


@app.on_event("startup")
async def startup_event():
    global yuanbao_service
    print("正在启动Yuanbao服务...")
    yuanbao_service = YuanbaoSpiderServer()
    await yuanbao_service.initialize()

    await yuanbao_service.create_new_node()
    print("Yuanbao服务启动完成")


@app.on_event("shutdown")
async def shutdown_event():
    global yuanbao_service
    if yuanbao_service and yuanbao_service.is_running:
        print("正在关闭Yuanbao服务...")
        try:
            await yuanbao_service.browser.close()
            await yuanbao_service.playwright.stop()
        except Exception as e:
            print(f"关闭服务时出错: {e}")
        yuanbao_service.is_running = False
        print("Yuanbao服务已关闭")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=3450)
