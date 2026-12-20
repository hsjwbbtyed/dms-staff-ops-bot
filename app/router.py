"""Turn a chat message into a feature call. Keyword based, one place to add features."""
from __future__ import annotations

import re
import dataclasses
from dataclasses import dataclass

from .core.dms import ACTIVE, EXTERNAL, INTERNAL, LEFT
from .core.security import extract_phone_digits, strip_mentions

HELP_CMD = "help"
RECALL_MSG = "recall_msg"          # delete messages the BOT sent (not 撤回 = undo a DMS change)
MENU_CMD = "menu"                  # 功能菜单卡片: one button per feature, shows how to type it
MULTI = "multi_delivery"           # switch 多人派送 on / off for a driver (external employee)
FLEET_BATCH = "fleet_batch"        # several lines, each one 添加 / 移除 <手机号> <组织> <岗位>: one confirm card for all of them
FLEET_MULTI = "fleet_multi"        # one message that adds and removes posts of the same person in the same group
UNDO = "undo"                      # put an employee back to the state before the bot's last change
BULK_RESIGN = "bulk_resign"        # set many internal temp workers to 离职 by filters (organisation + name prefix); admin, STATUS switch
QUERY_SITE = "query_site"        # "which 车队 are under 站点 X?" (read-only, same switch as 查询)
QUERY_ORG = "query_org"            # "does fleet X exist?" (read-only, same switch as 查询)
STATUS, RESET, GRANT, FLEET, FLEET_REMOVE, QUERY = ("status", "reset_pwd", "menu_grant", "fleet_add", "fleet_remove",
                                                    "query")
CHANGE_PHONE, CHANGE_PHONE_CONFIRM = "change_phone", "change_phone_confirm"
FLEET_SWAP = "fleet_swap"          # move a driver from his current 车队 to another one, posts unchanged
DRIVER_FIRST = "driver_first"      # put the Driver post first in a driver's post list of one organisation
CREATE_EXT = "create_external"     # create ONE external staff member (name, phone, mailbox, fleet; post chosen on the confirm card)
CREATE_EMP = "create_employee"      # create a regular internal employee from an HR employee number (name + mailbox come from HR)
CREATE = "create_staff"            # create internal temp-worker accounts (org + post + department + phones + mailbox)

# Taken from the raw text BEFORE mentions are stripped (strip_mentions would eat "@domain").
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
# Any of these means "reset a password": 重置 / 重置密码 / 密码重置 / 重设 / 重新设置 / 改密码 / 修改密码 / 找回密码 / 忘记密码 / 初始化密码 /
# reset / reset password / reset pwd / resetpwd / change password / forgot password
# Lark turns "phone email" into a markdown link [visible](mailto:hidden). The hidden target can differ from
# what the user typed/sees, so only the visible text is ever parsed.
_MAILTO = re.compile(r"\[([^\]]*)\]\(mailto:[^)]*\)")
_GRANT_WORD = re.compile(r"(?:开通|开启|开放|打开|赋予|授予|给予)(?=[^\n]{0,30}?(?:权限|功能|菜单))|(?:加|添加|新增|开通?|分配)\s*(?:菜单|功能)\s*权限|加权限|开权限|添加权限|分配权限|开通权限|菜单权限|add\s*权限|grant\s*权限"
                         r"|加功能权限|加个权限|加点权限|给权限|加功能|加个功能|开功能|开通功能|添加功能|新增功能|分配功能|加菜单|添加菜单|开菜单|开通菜单|授权|赋权|给.{0,12}?开(?:通)?权限"
                         r"|\bgive\b.{0,30}?\b(?:permissions?|perms?|access)\b|\b(?:add|assign|give)[\s\-_]*(?:menu[\s\-_]*)?(?:permissions?|perms?|access|menus?|functions?)\b|\bgrant(?:\s+(?:menu\s+)?(?:permissions?|perms?|access|menus?))?\b", re.I)
# 减权限: the verb must sit right next to 权限 / menu / permission ("减权限", "删菜单权限", "remove permission", "revoke access")
_GRANT_RM_WORD = re.compile(r"(?:减|删除|删掉|删|移除|取消|收回|去掉|撤销|撤掉|回收)\s*(?:菜单|功能)?\s*权限|减\s*(?:菜单|功能)|删\s*(?:菜单|功能)|(?:取消|收回|撤销|回收|去掉|移除)\s*(?:授权|功能|菜单)"
                            r"|\b(?:remove|revoke|delete|del|drop|take[\s\-_]*away)[\s\-_]*(?:menu[\s\-_]*)?(?:permissions?|perms?|access|menus?)\b"
                            r"|\b(?:rm|remove|revoke)[\s\-_]*(?:menu|perm|permission)s?\b", re.I)
_RECALL_MSG_WORD = re.compile(r"^\s*(?:撤回|撤销|撤掉|删除|删掉|recall|delete)\s*(?:一下|下)?\s*(?:机器人)?(?:刚才的?|刚刚的?|上一条|那条|最近的?)?\s*(?:消息|message|messages|msg)\s*(?:(\d{1,2})\s*条?)?\s*(?:吧|一下|啊|哦|了|谢谢)?\s*$", re.I)
_UNDO_WORD = re.compile(r"^\s*(?:撤回|撤销|回滚|恢复上一步|(?:undo|rollback|revert)\b)", re.I)
_ORG_WORD = re.compile(r"车队|组织|站点|\b(?:fleet|org|organi[sz]ation|station)\b", re.I)
# "查站点车队 DFW01" / "DFW01 下的车队" / "DFW01 有哪些车队" / "list fleets under DFW01": the 车队 of one 站点
_SITE_FLEET_WORD = re.compile(
    r"(?:站点|site|station)\s*(?:下面?|里面?|的|旗下)?\s*(?:的\s*)?(?:所有|全部|各个)?\s*(?:车队|dsps?|fleets?)"
    r"|(?:下面?|里面?|旗下|名下)\s*(?:的\s*)?(?:所有|全部|各个)?\s*(?:车队|dsps?|fleets?)"
    r"|(?:有哪些|有什么|有几个|都有哪些|所有|全部)\s*(?:的\s*)?(?:车队|dsps?|fleets?)"
    r"|(?:车队|dsps?|fleets?)\s*(?:清单|列表|有哪些|有几个)"
    r"|\b(?:fleets?|dsps?)\s+(?:under|of|in|at|for)\b|\b(?:list|show)\s+(?:all\s+)?(?:the\s+)?(?:fleets?|dsps?)\b", re.I)
_SITE_FLEET_JUNK = re.compile(
    r"查询?|搜索?|列出?|看看?|看下|看一下|找|站点|车队|下面|里面|旗下|名下|下|里|的|所有|全部|各个|有哪些|都有哪些|有什么|有几个|清单|列表|"
    r"\b(?:list|show|all|the|under|of|in|at|for|site|station|fleets?|dsps?|which|what|are|is|there)\b|[?？,，、:：]", re.I)
_EXIST_WORD = re.compile(r"是否存在|存不存在|存在吗|存在不|存在么|有没有|是否有|有吗|有没|\b(?:exists?|existing)\b", re.I)
# read-only; only when nothing else matched. A lone 查 counts ("查 1121202600", "查1121202600") but not inside a
# word (检查 / 排查): no CJK character right before or after it.
_LEFT_WORD = re.compile(r"离职|开除|停用|禁用|\b(?:resign(?:ed)?|terminate[d]?|deactivate[d]?|disable[d]?|inactive|offboard|quit)\b", re.I)
_ACTIVE_WORD = re.compile(r"在职|在岗|复职|复工|恢复|激活|启用|开通|\b(?:reactivate[d]?|activate[d]?|active|enable[d]?|reinstate[d]?|rehire[d]?|restore[d]?)\b", re.I)
_STRONG_ACTIVE = re.compile(r"恢复|复职|复工|激活|启用|开通|\b(?:reactivate|activate|enable|reinstate|rehire|restore)\b", re.I)
# "改成在职" / "set to inactive": the status named after the verb is the goal
_GOAL = re.compile(r"(?:改|变|设|置|调|换|办理?)(?:成|为|到|回)?\s*(在职|离职|在岗)|"
                   r"(?:to|as)\s+(?:(active|enabled?)|(inactive|resigned|left|disabled?))\b", re.I)
_ACT_VERB = re.compile(r"改|变更|变成|设为|设置|置为|调成|调为|恢复|复职|复工|激活|启用|开通|办理|处理|标记|更新|修改|"
                       r"\b(?:set|change|make|mark|update|reactivate|activate|enable|reinstate|rehire|restore|"
                       r"deactivate|disable|terminate|offboard)\b", re.I)
_QUESTION = re.compile(r"吗|么|是不是|是否|有没有|还在|还是|现在是|什么状态|[?？]|\b(?:is|are|does|did|still|status)\b", re.I)
_QUERY_WORD = re.compile(r"查询|查看|查一下|查找|查查|搜索|检索|看看|看下|(?<![\u4e00-\u9fff])[查搜](?![\u4e00-\u9fff])"
                         r"|(?<![a-z])(?:query|select|search|find|lookup)(?![a-z])", re.I)   # "query779-703-4353": a digit may touch it
# "772 555 0001", "(772) 555-0001", "+1 772-555-0001" -> "7725550001" (11 digits with a leading 1 lose it, as in validate_phone)
# the separators after a country code are only consumed when there really is a "1" / "+1" (never the space before the number)
_SPACED_PHONE = re.compile(r"(?<![\d*])(?:\+?1[\s\-.]*)?\(?(\d{3})\)?[\s\-.]*(\d{3})[\s\-.]*(\d{4})(?!\d)")
_MENU_WORD = re.compile(r"^\W*(?:菜单|功能菜单|功能|功能列表|有哪些功能|有什么功能|能做什么|你能做什么|能干什么|能干嘛|你能干嘛|你会什么|你会啥|你有什么用|有啥功能|都有啥功能|都能做什么|咋用|menu|m|features?|what can you do|what do you do)\W*$", re.I)
_HELP_WORD = re.compile(r"^\W*(?:帮助|help|h|命令|指令|commands?|用法|怎么用|怎么使用|如何使用|使用说明|使用方法|说明|教程|怎么操作|\?|？|how to use|usage|guide)\W*$", re.I)     # the whole message is just "帮助"
_MASKED = re.compile(r"\d[\d\-]*\*{2,}[\d\-]*\d")      # "112***2600": a number copied from a masked display
_CJK_NO = r"(?<![\u4e00-\u9fff]){}(?![\u4e00-\u9fff])"                 # a lone character, not inside a word
_REMOVE_WORD = re.compile(r"移出|移除|去掉|删除|删掉|移走|撤掉|" + _CJK_NO.format("删")
                          + r"|\b(?:remove|delete|del|drop|revoke)\b", re.I)   # reverse of 添加; checked first
_DRIVER_FIRST_WORD = re.compile(
    r"driver\s*(?:岗位|角色)?\s*(?:置顶|置頂|放(?:到)?(?:最)?前(?:面)?|排(?:到)?(?:最)?(?:前面?|第一位?)|提(?:到)?(?:最)?前(?:面)?|优先|first|"
    r"(?:to|at|on)\s+(?:the\s+)?(?:top|front|first))|(?:置顶|置頂)\s*driver|\b(?:move|put|set|make)\s+driver\s+(?:to\s+|at\s+)?(?:the\s+)?(?:top|front|first)\b|"
    r"driver\s*(?:岗位|角色)\s*(?:置顶|放前面)", re.I)
_DSP_WORD = re.compile(r"(?<![A-Za-z])dsps?(?![A-Za-z])|车队|(?<![A-Za-z])fleets?(?![A-Za-z])|供应商|(?<![A-Za-z])suppliers?(?![A-Za-z])|\bbelongs?\s+to\b|属于谁|归谁", re.I)
_BELONG_WORD = re.compile(r"belongs?|属于|归属|所属|哪个|哪一个|哪家|哪支|是谁的|\bwhich\b|\bwhose\b|\bwho\s+owns\b", re.I)
_REPLACE_WORD = re.compile(r"替换成|替换为|替换|换成|换为|\b(?:replace|swap)\b", re.I)   # "X 换成 Y" = remove X + add Y
_LINK_WORDS = {"并", "并且", "同时", "然后", "再", "以及", "和", "与", "把", "将", "在", "从", "对", "and", "then", "also", "&", "+"}
_FILLER_SUFFIX = ("权限", "角色", "岗位")        # "manager权限" -> "manager" (only when glued to another word)
_FILLER = {"权限", "角色", "岗位", "职位", "站点", "车队", "组织", "一个", "的", "给", "把", "为", "当", "做", "担任", "作为", "任"}   # words people add around a command
_FILLER_EN = {"role", "roles", "post", "posts", "position", "positions", "permission", "permissions", "access",
              "and", "to", "for", "the", "a", "an", "as", "with", "also", "plus", "please", "pls",
              "from", "off", "of", "in", "at", "into", "on", "can", "could", "you", "him", "her", "them", "his", "their", "is", "was", "be", "kindly"}   # "remove manager role", "transfer to X role driver"


def _is_filler(w: str) -> bool:
    return w in _FILLER or w.casefold() in _FILLER_EN


_ADD_WORD = re.compile(r"添加|加入|新增|增加|新加|追加|加角色|加岗位|加个岗位|加个角色|加点岗位|开岗位|开通岗位|分配角色|分配岗位|加到|" + _CJK_NO.format("加")
                       + r"|\b(?:add|assign|append)\b", re.I)        # after _GRANT_WORD: "添加权限 …" is the menu feature
_RESET_WORD = re.compile(r"重置|重设|重新设置|重新设定|初始化密码|改密码|改密|修改密码|更改密码|找回密码|忘记密码|忘了密码|重发密码|发送密码|发新密码"
                         r"|\b(?:reset|change|forgot(?:ten)?|forget)[\s_-]*(?:password|pwd|pw)\b|\breset\b|\bresetpwd\b", re.I)
_CHANGE_PHONE_WORD = re.compile(r"改手机号")
_SWAP_WORD = re.compile(r"换车队|转车队|调车队|改车队|转移车队|迁移车队|移动车队|换到|转到|调到|转入|转去|换去|转至|调至|换至|改到|移到|移至|转移到|转移至|迁到|迁移到|转移|"
                        r"(?:^|(?<=\s))[转换调]\s*(?=[A-Za-z][\w.]*-[\w.]+)|(?<=\d)\s*[转换]\s*(?=[A-Za-z])|(?<=\d)\s+to\s+(?=[A-Za-z][-\w]*(?:\s+(?:dry|试运行))?\s*$)|"          # "8457793380 转SWF-DFR": a bare 转 / 换 right after the number, before a fleet name

                        r"\b(?:transfer|switch|move)\b(?:\s+(?:him|her|them|driver))?(?:\s+to)?(?:\s+fleet)?\b", re.I)
_MULTI_WORD = re.compile(r"多人派送|\bmulti[\s_-]?delivery\b", re.I)
_MULTI_OFF = re.compile(r"关闭|关掉|停用|禁用|取消|去掉|\b(?:disable|turn\s+off|off|close)\b", re.I)
_MULTI_ON = re.compile(r"开通|开启|打开|启用|开一下|\b(?:enable|turn\s+on|on|open)\b", re.I)
_CREATE_EXT_WORD = re.compile(r"(?:创建|新建|开户|录入|建)\s*(?:一个|个)?\s*外部(?:员工|司机|人员|账号|账户)?|\bcreate\s+external\b", re.I)
# "新增临时工" / "添加临时工账号" / "新增一个临时员工": creating an internal temp-worker account, never a post; "新增司机" / "新增外部员工" on its own: a new driver account
_TEMP_CREATE = re.compile(r"(?:新增|添加|增加|新建|新开|开)\s*(?:一个|个)?\s*临时(?:工|员工)(?:账号|账户)?")
_EMP_CREATE = re.compile(r"(?:创建|新建|新增|开通)\s*(?:一个|个)?\s*(?:内部正式员工|内部员工|正式员工)(?:账号|账户)?|\bcreate\s+(?:an?\s+)?(?:internal\s+)?employee\b", re.I)
_BULK_RESIGN = re.compile(r"批量\s*(?:设[置为成]?|改[为成]?|办|做)?\s*离职|\bbulk\s+(?:resign|deactivate)\b", re.I)
_BULK_ORG = re.compile(r"(?:所属)?组织\s*(?:字段)?\s*(?:为|是|=|:|：)\s*(.+?)\s*(?=$|[,，。；;]|姓名|名字|\bname\b)", re.I)
_BULK_PREFIX = re.compile(r"(?:姓名|名字|name)\s*(?:开头为|开头是|开头\s*[=:：]?|以|starts?\s*with|[=:：])\s*([^\s,，。；;=:：]+?)\s*(?:开头)?(?=\s|$|[,，。；;])", re.I)
_EXT_CREATE_BARE = re.compile(r"^\s*(?:新增|添加|增加|新建|新开)\s*(?:一个|个)?\s*(?:外部员工|外部|司机)(?:账号|账户)?\s*$")
_CREATE_WORD = re.compile(r"创建|新建|开户|建账号|建账户|建号|开账号|\b(?:create|new\s+accounts?)\b", re.I)
_CREATE_FILLER = {"账号", "账户", "帐号", "个", "临时工", "account", "accounts", "for", "of"}
# "<号码> 这个是谁" / "who is <号码>" / "<号码> 是谁的号" / "<号码> 什么情况": asking about a number is a lookup
_WHO_WORD = re.compile(r"是谁|谁是|谁的|(?<![\u4e00-\u9fff])谁(?![\u4e00-\u9fff])|哪位|哪个人|什么人|是啥|什么情况|怎么回事|啥情况|信息|资料|详情|账号情况|"
                       r"\b(?:who|whose|who's|info|details?|belongs?\s+to|owner)\b", re.I)
_CAPTCHA_WORD = re.compile(r"验证码|captcha", re.I)


_LEAD = re.compile(r"^(?:[#<\[「『“\"'‘【《]|(?:tel|phone|mobile|id|no)[:：#]?|手机号码|手机号|手机|电话|号码|工号|员工\s*id|员工号|账号)+", re.I)
_TRAIL = re.compile(r"(?:[。！!？?，,、；;：:」』”\"'’>】》\]]|号码|号|的|吧|呢|啊|吗)+$")


def _unwrap(w: str) -> str:
    """A number as people really type it: "7725550001。", "「7725550001」", "tel:7725550001", "手机号7725550001", "7725550001的",
    "#700001" -> the bare number word. Anything that is not such a wrapper is left alone."""
    w2 = _TRAIL.sub("", _LEAD.sub("", w))
    return w2 or w


def _job_word(w: str) -> str | None:
    """An employee number written as a word: 6 digits, or GL + digits."""
    w = _unwrap(w)
    return w.upper() if re.fullmatch(r"gl\d{4,9}|\d{6}", w, re.I) else None


def _pull_job(ws: list, phones: tuple) -> tuple[str, list]:
    """No phone in the message: ONE word that is an employee number (6 digits / GL…) names the driver instead. Returns it and the
    remaining words. Two of them (or a phone present) = nothing is pulled out."""
    if phones:
        return "", ws
    jobs = list(dict.fromkeys(j for w in ws if (j := _job_word(w))))
    if len(jobs) != 1:
        return "", ws
    return jobs[0], [w for w in ws if not _job_word(w)]


def _phone_word(w: str) -> str | None:
    """A whitespace-separated word that is a phone number: its digits. No fixed length (7 to 15 digits: US numbers, labour workers'
    12-digit ids ...); an 11-digit number with a leading 1 loses the 1 (US country code)."""
    w = _unwrap(w)
    if not re.fullmatch(r"\+?[\d\-().]{7,22}", w):
        return None
    d = re.sub(r"\D", "", w)
    if len(d) == 11 and d[0] == "1":              # US country code, same rule as validate_phone
        d = d[1:]
    return d if 7 <= len(d) <= 15 else None


def _long_number_word(w: str) -> str | None:
    """A number of any length from 7 digits (people make up test numbers like 20250000001): its digits, as typed."""
    w = _unwrap(w)
    if not re.fullmatch(r"\+?[\d\-().]{7,24}", w):
        return None
    d = re.sub(r"\D", "", w)
    return d if 7 <= len(d) <= 15 else None


def _any_number_word(w: str) -> str | None:
    """加权限 only: whatever number a person typed, 5-20 digits (phones of labour workers come in every length)."""
    w = _unwrap(w)
    if not re.fullmatch(r"\+?[\d\-().]{5,28}", w):
        return None
    d = re.sub(r"\D", "", w)
    return d if 5 <= len(d) <= 20 else None


@dataclass(frozen=True)
class Route:
    feature: str
    phone: str | None            # raw digits, validated later by the feature
    status: str = ""             # status feature: target status
    dry: bool = False
    kind_hint: str | None = None  # reset: force EXTERNAL / INTERNAL
    email: str = ""              # reset: destination mailbox typed in the command (lower-cased), "" = none
    site: str = ""               # grant: 所属组织 name, e.g. DFW01
    rest: str = ""               # grant: "<菜单系统> <菜单名>", resolved by the feature against DMS
    phones: tuple[str, ...] = ()  # grant: phone numbers given instead of a site (raw digits, in order, de-duplicated)
    words: tuple[str, ...] = ()   # fleet_add: the non-phone words (organisation name and post, any order)
    ops: tuple[tuple[str, tuple[str, ...]], ...] = ()   # fleet_multi: (("add"|"remove", post words), ...) in written order
    new_phone: str | None = None  # change_phone: raw digits of the new number
    targets: tuple[tuple[str | None, str], ...] = ()   # query: several (phone, employee number) pairs, one per line
    job: str = ""                 # reset: an internal employee's 员工工号 (no phone given); query: an employee number
    batch: tuple = ()             # fleet_batch: (("add" | "remove", phone, words), ...) one per line
    name: str = ""                # query: a driver's full name (外部员工), asked for with 名字 / name
    count: int = 0                # recall_msg: how many of the latest bot messages (0 = one)
    remove: bool = False          # grant: 减权限 (take the menu away instead of adding it)
    captcha: str = ""             # change_phone_confirm: the SMS code the requester typed back
    dsp: bool = False             # query: "which DSP (车队) does this person belong to?"
    menu_only: bool = False       # menu_grant: the words said 菜单 / 功能 (not just 权限): never roles, never an external driver
    scope: str = ""               # fleet_add / fleet_remove / menu_grant: "internal" / "external" when the text says 内部 / 外部


HELP_LINES = {          # the bot lists only the features that are switched on (and, for 加权限, only in a private chat)
    "query": "· 查询：查 / 查询 / query / select / search / find / lookup <手机号>，看这个人的站点、岗位和权限（也可以写 6 位员工号，如 查 700001；换行写多个号码可一次查多人，最多 10 个）\n· 按姓名查人：查 <姓名>（如 查 John Smith、查 李小红，也可写 查名字 …）；外部员工（司机）要写完整姓名，内部员工写姓名的一部分也行\n· 站点下的车队：查站点车队 <站点名>（如 查站点车队 DFW01，也可写 DFW01 有哪些车队）\n"
             "· 查车队：查车队 / check fleet <名称>（也可写 是否存在 / exists），看这个组织/车队在不在 DMS",
    "fleet": "· 添加岗位：添加 / 新增 / 加入 / add / assign / append <手机号> <组织或车队> <岗位>\n"
             "· 移除岗位：移除 / 移出 / 删除 / 去掉 / remove / delete / del / drop / revoke <手机号> <组织或车队> <岗位>\n"
             "  顺序不限；一条里可同时添加并移除；换岗位写「把A换成B」/ replace / swap；外部员工可用员工ID（6 位）代替手机号；内部员工（仅管理员）用手机号或工号，可写「内部」，如 添加 内部 501059 EWR.H <岗位>\n"
             "· Driver 置顶：driver置顶 / 置顶 driver / driver first <手机号或员工ID> <组织或车队>，把 Driver 排到这个组织岗位列表的最前面，其他岗位按原顺序排在后面（没有 Driver 会先加上；可发「撤回」改回）\n"
             "· 多人派送：开通多人派送 / 关闭多人派送 <手机号或工号>（司机；多人时每行写一个，可发「撤回」改回）",
    # shown only in a private chat with an allowed person (help_text(private=True)); never in groups
    "grant": "· 加权限：加权限 / add menu / add permission / grant <手机号或工号…> <菜单名>，给这几个人加菜单权限。菜单名说个大概就行（如 路区集包），机器人会翻遍所有菜单系统自己找，不用写站点、也不用写菜单系统，顺序不限；想给某站点所有单站点临时工一起开，写 加权限 <站点> <菜单名>",
    "grant_rm": "· 减权限：减权限 / 删权限 / 取消权限 / remove menu / revoke <手机号或工号…> <菜单名>，去掉这几个人的某个菜单权限（只去掉这个菜单和它的下级，其他权限不动；加错了也可以用它改回来，或直接发「撤回」撤销刚才那次加权限）",
    "create": "· 创建账号：创建 / 新建 / create <组织/车队> <岗位> <部门> <手机号…> <邮箱>，一个手机号一个账号（最多 5 个），顺序不限，初始密码发到该邮箱；创建后不能撤回",
    "create_ext": "· 创建外部员工：发「创建外部员工」，机器人发一张卡片，填姓名、手机号、邮箱、车队，再点选岗位和是否开通多人派送；初始密码发到该邮箱，创建后不能撤回",
    "fleet_swap": "· 换车队：换车队 / 转车队 / transfer <手机号> <新车队>，司机从现在的车队换到新车队，岗位不变（原车队自动识别）",
    "recall_msg": "· 撤回消息：撤回消息 [条数] / 删除消息 / recall message，删掉机器人刚发的消息（默认 1 条，最多 10 条，只限 24 小时内；也可以引用某条机器人消息再发「撤回消息」）。只删消息，不会撤销已经改了的 DMS 数据",
    "undo": "· 撤回：撤回 / 撤销 / 回滚 / undo / rollback / revert [<手机号>]，撤销机器人对这个人做的上一步修改，可连续撤回",
    "reset": "· 重置密码：重置 / 改密码 / reset <手机号> <邮箱>（邮箱必填，顺序不限，新密码发到该邮箱）；内部员工写「重置 内部 / internal <手机号>」；外部 external",
    "status": "· 在职状态：离职 / 开除 / resign / terminate / inactive <手机号>；在职 / 复职 / activate / reactivate / active <手机号>",
    "change_phone": "· 改手机号 <旧号> <新号>：改司机手机号（顺序不限，可用「旧」「新」标出），之后回复 验证码 <码>",
}
# English counterpart of HELP_LINES (same keys). Only command words the router really understands are listed.
HELP_EN = {
    "query": "· Look up: query / search / find / lookup <phone>, a 6-digit employee ID (e.g. query 700001) or a name (e.g. find John Smith; drivers need the full name, internal staff a part of it); one number per line looks up several people (max 10). Fleets of a site: fleets under DFW01.\n"
             "· Driver by name: find name <full name> (e.g. find name John Smith; external drivers only, the full name is needed)\n"
             "· Fleet exists?: check fleet <name> / <name> exists",
    "fleet": "· Add a post: add / assign / append <phone> <org or fleet> <post>\n"
             "· Remove a post: remove / delete / drop / revoke <phone> <org or fleet> <post>\n"
             "  Any order; one message can add and remove; swap a post: replace A with B / swap\n"
             "· Multi-delivery: enable multi delivery / disable multi delivery <phone or employee ID> (drivers; one person per line for several; undo with \"undo\")",
    "grant": "· Add menu assign: add menu / add permission / grant <phones or employee numbers…> <menu name>",
    "grant_rm": "· Remove menu assign: remove menu / revoke <phones or employee numbers…> <menu name>",
    "create": "· Create an account: create <org/fleet> <post> <department> <phones…> <email> (one account per phone, max 5; the initial password goes to that email; cannot be undone)",
    "create_ext": "· Create external staff (driver): type \"create external\" and fill in the card (name, phone, email, fleet), then pick the post; the initial password goes to that email; cannot be undone",
    "fleet_swap": "· Change fleet: transfer <phone> <new fleet> (the driver moves from the current fleet to the new one; the post stays)",
    "recall_msg": "· Delete bot messages: recall message [count] (default 1, max 10, within 24 hours; or quote a bot message and send \"recall message\"). Only deletes messages, does not undo DMS changes.",
    "undo": "· Undo: undo / rollback / revert [<phone>] reverts the bot's last change to that person; repeat to go further back",
    "reset": "· Reset password: reset <phone> <email> (email required, any order); internal staff: reset internal <phone>; external staff: reset external <phone>",
    "status": "· Employment status: resign / terminate / inactive <phone>; activate / reactivate / active <phone>",
    "change_phone": "· Change a driver's phone: use the menu form (type \"menu\"), or the Chinese command 改手机号 <old> <new>, then reply 验证码 <code> with the SMS code",
}
# 功能菜单: key (same keys as HELP_LINES) -> (button text, what to type). The button only shows the usage; it runs nothing.
MENU_ITEMS = {
    "query": ("查询某人 / 车队 · Look up a person or fleet", "查 <手机号或6位工号>\n查 <姓名>（如 查 John Smith / 查 李小红）\n这个号码是谁 <手机号>\n谁 <手机号或工号>（也可以写在号码后面）\n查车队 <车队名>"),
    "query_site": ("查某站点下的所有车队 · Fleets of a site", "查站点车队 <站点名>（如 查站点车队 DFW01）\n<站点名> 下的车队 / DFW01 有哪些车队 / list fleets under DFW01\n只读，列出这个站点下面所有的车队"),
    "fleet": ("添加 / 移除岗位 · Add / remove a post", "添加 <手机号> <组织或车队> <岗位>\n移除 <手机号> <组织或车队> <岗位>\n顺序不限，一条里可以同时加和移除"),
    "driver_first": ("Driver 岗位置顶 · Move the Driver post to the top", "driver置顶 <手机号或员工ID> [组织]\n把他在这个组织下的 Driver 岗位排到第一个（他只有一个组织时可以不写组织），其他岗位原样排在后面；有快照，可以「撤回」"),
    "fleet_swap": ("换车队（岗位不变）· Change fleet (post stays)", "换车队 <手机号> <新车队>\n原车队自动识别；他挂着多个车队时把要换掉的也写上"),
    "grant": ("菜单权限：加 / 减（仅私聊、仅管理员）· Menu assign: add / remove (DM only, admins only)", "加权限 7725550001 路区集包\n加权限 7725550001 7725550002 站点签入（多人同一个菜单）\n只写菜单名就行：不用写站点、不用写菜单系统（站点PDA 等），机器人翻遍所有菜单系统的整棵树去找；找到多个只列出来让你选，不会乱授予"),
    "create_hub": ("创建账号 · Create account", "创建账号 → 选类别：临时工 / 内部员工（正式）/ 外部员工（司机）\n也可以直接发：新增临时工、创建内部员工、创建外部员工（只发这几个词会弹对应的表单）"),
    "create": ("创建临时工账号 · Create temp-worker account", "创建 <组织/车队> <岗位> <部门> <手机号…> <邮箱>\n一个手机号一个账号，最多 5 个，初始密码发到该邮箱；创建后不能撤回"),
    "create_emp": ("创建内部员工（正式员工）· Create internal employee", "创建内部员工 <工号> <手机号> <组织/车队> <岗位> <部门>\n姓名和邮箱从公司人事系统按工号带出（如 GU700043）；创建后不能撤回"),
    "create_ext": ("创建外部员工（司机）· Create external staff (driver)", "创建外部员工\n机器人发一张卡片：填姓名、手机号、邮箱、车队，再点选岗位；初始密码发到该邮箱；创建后不能撤回"),
    "reset": ("重置密码 · Reset password", "重置 <手机号> <邮箱>\n内部员工：重置 内部 <手机号>"),
    "status": ("离职 / 复职 · Resign / reactivate", "离职 <手机号或工号>\n复职 <手机号或工号>\n批量离职（管理员）：批量离职 类型=临时工 组织=EWR Sorting Management 姓名开头=EWR（表单里不填手机号、填下面三项就是批量）"),
    "change_phone": ("改司机手机号 · Change a driver's phone", "改手机号 <旧号> <新号>\n之后回复：验证码 <码>"),
    "recall_msg": ("撤回机器人发的消息 · Delete the bot's messages", "撤回消息\n撤回消息 3\n引用某条机器人消息，再发：撤回消息\n（只删消息，不会撤销已改的 DMS 数据；要撤销修改用「撤回 手机号」）"),
    "undo": ("撤回上一步修改 · Undo the last change", "撤回 [<手机号>]\n可连续撤回"),
}
# 功能菜单里的填表卡片: key -> (title, fields, command template). A field is (name, label, placeholder) or, for a
# drop-down, (name, label, ("选项1", "选项2")). The submitted text goes through route() like a typed command, so every
# check (who may, the confirm card, the audit) is the same as for the command.
MENU_FORMS = {
    "query": ("查询某人 · Look up a person", [("id", "手机号、员工号、姓名或车队名称 · Phone, employee ID, name or fleet name",
              "如 7725550001 / 700001 / John Smith / 李小红 / BPT-KRV；号码可多个，用空格隔开，最多 10 个 · e.g. 7725550001 / 700001 / John Smith / BPT-KRV; several numbers separated by spaces, max 10")], "查 {id}"),
    "query_site": ("查某站点下的所有车队 · Fleets of a site", [("site", "站点名称 · Site name", "如 DFW01 · e.g. DFW01")], "查站点车队 {site}"),
    "create_emp": ("创建内部员工 · Create internal employee", [("job", "工号 · Employee number", "如 GU700043 · e.g. GU700043"),
                   ("phone", "手机号 · Phone", "如 7725550001 · e.g. 7725550001"),
                   ("org", "组织 / 车队 · Organisation / fleet", "如 DFW01 · e.g. DFW01"),
                   ("post", "岗位 · Post", "如 站点路区集包（写一部分也行）· e.g. a part of the post name"),
                   ("dept", "部门 · Department", "如 NE Team · e.g. NE Team")], "创建内部员工 {job} {phone} {org} {post} {dept}"),
    "fleet": ("添加 / 移除岗位 · Add / remove a post", [("op", "要做什么 · Action", (("添加 Add", "添加"), ("移除 Remove", "移除"))),
                              ("scope", "员工类型 · Employee type", (("外部员工 External（司机等）", "外部"), ("内部员工 Internal（仅管理员）", "内部"))),
                              ("phone", "手机号或工号 · Phone or employee number", "外部员工：手机号或员工ID；内部员工：手机号或工号（如 GL700509 / 501059）· external: phone or employee ID; internal: phone or GL number"),
                              ("org", "组织或车队 · Organisation or fleet", "如 LDJ-M88 · e.g. LDJ-M88"),
                              ("post", "岗位 · Post", "如 Driver · e.g. Driver")], "{op} {scope} {phone} {org} {post}"),
    "driver_first": ("Driver 岗位置顶 · Driver post first", [("phone", "手机号或员工ID · Phone or employee ID", "外部员工（司机）· the external employee"),
                     ("org", "组织或车队（他只有一个组织可不填）· Organisation or fleet (optional if he has just one)", "如 LDJ-M88 · e.g. LDJ-M88")], "driver置顶 {phone} {org}"),
    "fleet_swap": ("换车队（岗位不变）· Change fleet (post stays)", [("phone", "手机号或员工ID · Phone or employee ID", "外部员工的手机号或员工ID · the external employee's phone or employee ID"),
                   ("new", "新车队 · New fleet", "只写新车队，原车队自动识别 · only the new fleet; the old one is detected")],
                   "换车队 {phone} {new}"),
    "grant": ("菜单权限：加 / 减（仅管理员）· Menu assign: add / remove (admins only)", [("op", "要做什么 · Action", (("加权限 Add", "加权限"), ("减权限 Remove", "减权限"))),
                           ("phones", "手机号或工号（可多个）· Phones or employee numbers (several allowed)", "多个用空格或逗号隔开，最多 50 个 · separate with spaces or commas, max 50"),
                           ("menu", "菜单名 · Menu name", "说个大概就行，如 路区集包 · a rough name is enough, e.g. 路区集包")], "{op} {phones} {menu}"),
    "create": ("创建临时工账号 · Create temp-worker account", [("org", "组织 / 车队 · Organisation / fleet", "如 TAL-AMG · e.g. TAL-AMG"), ("post", "岗位 · Post", "如 DSP Sorter · e.g. DSP Sorter"),
                             ("dept", "部门 · Department", "如 NE Team · e.g. NE Team"),
                             ("phones", "手机号（一个号一个账号，最多 5 个）· Phones (one account each, max 5)", "多个用空格或逗号隔开 · separate with spaces or commas"),
                             ("email", "接收初始密码的邮箱 · Email that receives the initial password", "gmail / outlook 等 · gmail / outlook etc.")], "创建 {org} {post} {dept} {phones} {email}"),
    # ONE form: a phone number / employee number = that one person; no number but the three filters = everybody that matches (admins only)
    "status": ("离职 / 复职 · Resign / reactivate", [("op", "要做什么 · Action", (("离职 Resign", "离职"), ("复职 Reactivate", "复职"))),
                                           ("phone", "手机号或工号（给了就只处理这一个人）· Phone or employee number (one person)", "单个人：员工手机号或工号 · one person: phone or employee number"),
                                           ("kind", "批量（不填手机号时用，管理员）：员工类型 · Bulk (no phone, admins): type",
                                            (("不批量 · not a bulk", ""), ("临时工 Temp worker", "临时工"), ("正式员工 Regular employee", "正式员工"))),
                                           ("org", "批量：所属组织或部门 · Bulk: organisation or department", "如 EWR Sorting Management · e.g. EWR Sorting Management"),
                                           ("prefix", "批量：姓名开头 · Bulk: name starts with", "如 EWR（至少 2 个字符）· e.g. EWR (at least 2 characters)")], "{op} {phone}"),
    "reset": ("重置密码 · Reset password", [("phone", "手机号 · Phone", "员工手机号 · the employee's phone number"),
                                       ("email", "接收新密码的邮箱 · Email that receives the new password", "gmail / outlook 等外部邮箱 · an external mailbox such as gmail / outlook")],
              "重置 {phone} {email}"),
    "change_phone": ("改司机手机号 · Change a driver's phone", [("old", "旧手机号 · Old phone", ""), ("new", "新手机号 · New phone", "")], "改手机号 旧 {old} 新 {new}"),
    "undo": ("撤回上一步修改 · Undo the last change", [("phone", "手机号（不填 = 撤回我自己的上一步）· Phone (empty = undo my own last change)", "可不填 · optional")], "撤回 {phone}"),
    # the number is handled by the bot itself (it recalls the messages ABOVE the card, never the card): see _on_menu_form
    "recall_msg": ("撤回机器人发的消息 · Delete the bot's messages", [("n", "撤回几条（填数字，1 到 10）· How many to delete (1 to 10)",
                   "如 3：撤回机器人在本群最近发的 3 条消息 · e.g. 3: deletes the bot's last 3 messages in this chat")], "撤回消息 {n}"),
}
OPTIONAL_FIELDS = {"undo": {"phone"}, "create_emp": {"dept"}, "status": {"phone", "kind", "org", "prefix"}, "driver_first": {"org"}}       # create_emp: 部门 is a drop-down OR a typed box (checked in the bot)
UNKNOWN = "没看懂这条指令。发「帮助」查看用法。"


def help_text(enabled=None, private: bool = False) -> str:
    keys = [k for k in HELP_LINES if (enabled is None or k in enabled) and (private or k not in ("grant", "grant_rm"))]
    lines = [HELP_LINES[k] for k in keys]
    en = [HELP_EN[k] for k in keys if k in HELP_EN]
    return "\n".join(["用法（@我 + 指令，中英文都行，手机号写完整 10 位）：", *lines,
                      "· 功能列表：发「功能」/ menu / /m 弹出按钮卡片，点哪个功能就告诉你怎么发\n· 帮助：帮助 / help / /help / /h / ? / 用法", "\n后面加 dry / 试运行 只预览，不修改。",
                      "\n—— English ——", "Usage (@ me + a command; Chinese or English both work; write the full 10-digit phone):", *en,
                      "· Menu: type menu / /m to get a card with buttons and forms\n· Help: help / /h / ?", "\nAdd \"dry\" at the end to preview only; nothing is changed."])


HELP = help_text()


def _trim_suffix(w: str) -> str:
    for suf in _FILLER_SUFFIX:
        if w.endswith(suf) and len(w) > len(suf):
            return w[: -len(suf)]
    return w


_OLD_MARK = {"旧", "原", "旧号", "原号", "旧手机号", "原手机号", "old", "from"}
_NEW_MARK = {"新", "新号", "新手机号", "new", "to"}


def _old_new(before: str, after: str) -> tuple[str | None, str | None]:
    """The two numbers of a change-phone command in any order: a number right after 旧/原/old is the old one, after
    新/new the new one; unmarked numbers are filled in the order written (old first), so "A 改手机号 B",
    "改手机号 A B" and "A B 改手机号" all mean A -> B. A single unmarked number keeps its positional meaning:
    before the keyword = old, after it = new."""
    items = [(w.lower(), side) for side, part in (("b", before), ("a", after))
             for w in re.sub(r"[,，、;；]", " ", part).split()]
    old = new = None
    unmarked: list[tuple[str, str]] = []
    for i, (w, side) in enumerate(items):
        d = _phone_word(w)
        if not d:
            continue
        mark = items[i - 1][0] if i else ""
        if mark in _OLD_MARK and old is None:
            old = d
        elif mark in _NEW_MARK and new is None:
            new = d
        else:
            unmarked.append((d, side))
    if old is None and new is None and len(unmarked) == 1:
        d, side = unmarked[0]
        return (d, None) if side == "b" else (None, d)
    for d, _side in unmarked:
        if old is None:
            old = d
        elif new is None:
            new = d
    return old, new


def _compound(t: str, dry: bool) -> "Route":
    """`添加 A 并删除 B`, `<号码> LDJ-M88 添加 A 移除 B`, `把 B 换成 A`, `replace B with A`: several post changes for the
    same person in the same organisation. Each action word owns the words up to the next action word; the organisation
    word is found later by name (it may sit anywhere); `换成` / `replace…with` mean remove the old + add the new."""
    text = re.sub(r"试运行|\bdry\b", " ", t, flags=re.I)

    def toks(seg: str) -> list[str]:
        return re.sub(r"[,，、;；]", " ", seg).split()

    def keep(words) -> tuple[str, ...]:
        return tuple(_trim_suffix(w) for w in words if not _phone_word(w) and not (job and _job_word(w)) and not _is_filler(w)
                     and w.lower() not in _LINK_WORDS)

    phones = tuple(dict.fromkeys(d for w in toks(text) if (d := _phone_word(w))))
    job, _rest = _pull_job(toks(text), phones)
    found = sorted((m.start(), m.end(), kind) for kind, rx in (("add", _ADD_WORD), ("remove", _REMOVE_WORD),
                                                                ("replace", _REPLACE_WORD)) for m in rx.finditer(text))
    marks: list[tuple[int, int, str]] = []
    for s, e, kind in found:                      # overlapping hits (替换成 contains 替换): keep the first
        if not marks or s >= marks[-1][1]:
            marks.append((s, e, kind))
    rep = next((m for m in marks if m[2] == "replace"), None)
    if rep:
        s, e, _ = rep
        marker = text[s:e].lower()
        before, after = toks(text[:s]), toks(text[e:])
        shared: list[str] = []
        if marker in ("replace", "swap", "替换"):             # "replace X with Y" / "替换 X 为 Y"
            sep = next((i for i, w in enumerate(after) if w.lower() in ("with", "为", "成", "by", "to")), None)
            if sep is not None:
                shared, old, new = before, after[:sep], after[sep + 1:]
            else:
                old, new = before, after
        else:                                                  # "X 换成 Y"
            old, new = before, after
        return Route(FLEET_MULTI, phones[0] if phones else None, dry=dry, phones=phones, words=keep(shared), job=job,
                     ops=(("remove", keep(old)), ("add", keep(new))))
    ops = []
    for i, (s, e, kind) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        ops.append((kind, keep(toks(text[e:end]))))
    return Route(FLEET_MULTI, phones[0] if phones else None, dry=dry, phones=phones, job=job,
                 words=keep(toks(text[:marks[0][0]])), ops=tuple(ops))


def _squash(s: str) -> str:
    """"(203) 202-6001" / "1 203 202 6001" -> 5550100001. A plain run of digits is left exactly as typed: an 11-digit
    number starting with 1 may be a made-up test number, not a US number with a country code."""
    return _SPACED_PHONE.sub(lambda m: m.group(0) if m.group(0).isdigit() else m.group(1) + m.group(2) + m.group(3), s)


_JOB_TOKEN = re.compile(r"(?<![A-Za-z0-9])(gl\d{4,9}|\d{6})(?!\d)", re.I)


def _job_in(t: str) -> str:
    """An employee number in the text: a whitespace-separated word first, else one glued to Chinese words ("查700509",
    "谁GL700509"). Never a piece of a longer run of digits or letters, so a 10-digit phone is not cut up."""
    w = next((w for w in re.split(r"[\s,，、;；]+", t) if re.fullmatch(r"gl\d{4,9}|\d{6}", w, re.I)), "")
    if w:
        return w.upper()
    m = _JOB_TOKEN.search(t)
    return m.group(1).upper() if m else ""


MAX_QUERY_TARGETS = 10


def _line_target(line: str) -> tuple[str | None, str] | None:
    """One line of a multi-query: a phone number (any length >= 6), or a 6-digit / GL employee number. None = no number."""
    line = _squash(line)
    phone = extract_phone_digits(line)
    if phone is None:
        return None
    job = ""
    if len(re.sub(r"\D", "", phone)) not in (10, 11):
        job = _job_in(line)
    return phone, job


def _multi_targets(text: str) -> tuple[tuple[str | None, str], ...]:
    """Every line that carries a number, in order, de-duplicated. Only meaningful when the text has several lines."""
    out: dict[tuple, None] = {}
    for line in re.split(r"[\r\n]+", strip_mentions(text)):
        tg = _line_target(line) if line.strip() else None
        if tg:
            out.setdefault(tg)
    return tuple(out)


_NAME_QUERY = re.compile(
    r"^\s*(?:(?:查询?|搜索?|找|看)\s*(?:一下)?\s*(?:司机)?\s*(?:名字|姓名|名称)\s*(?:是|叫)?|按\s*(?:名字|姓名)\s*查(?:询)?|"
    r"(?:query|search|find|lookup|look\s*up)\s+(?:driver\s+)?name)\s*[:：]?\s*(?P<n>\S.*?)\s*$", re.I)


# "查 John Smith" / "find Maria Lopez Garcia" / "谁是 John Smith": two or more plain letter words and no number at all: a person, not an organisation
_PLAIN_NAME = re.compile(
    r"^\s*(?:查询?|搜索?|找|看|find|search|lookup|look\s*up|who\s+is|谁是)\s*[:：]?\s*(?!(?:fleet|org|dsp|station|site|name)\b)"
    r"(?P<n>[A-Za-z][A-Za-z'.]*(?:\s+[A-Za-z][A-Za-z'.]*)+)\s*$", re.I)

_CJK_NAME = re.compile(r"^\s*(?:查询?|搜索?|找|看|谁是)\s*[:：]?\s*(?P<n>(?!(?:车队|站点|组织|菜单|权限|名字|姓名|司机|帮助|功能|岗位|全部|所有)$)[\u4e00-\u9fff·]{2,4})\s*$")

_SCOPE_RX = re.compile(r"(?<![\u4e00-\u9fff])(内部员工|外部员工|内部|外部)(?![\u4e00-\u9fff])|\b(internal|external)\b(?:\s+(?:staff|employee)s?)?", re.I)
_SCOPE_FEATURES = {FLEET, FLEET_REMOVE, GRANT, FLEET_SWAP}


def route(text: str) -> Route | None:
    """`route_raw` plus the 内部 / 外部 (internal / external employee) word: it is not part of the organisation or post name,
    it only says which kind of employee the number belongs to."""
    r = route_raw(text)
    if r is not None and r.feature == QUERY and r.name:          # "查名字 外部 John Smith": the type word is not part of the name
        name = " ".join(w for w in r.name.split() if not _SCOPE_RX.fullmatch(w))
        return dataclasses.replace(r, name=name) if name and name != r.name else r
    if r is None or r.feature not in _SCOPE_FEATURES or r.remove and r.feature == GRANT:
        return r
    hits = {(m.group(1) or m.group(2)).lower() for w in (*r.words, r.rest) for m in _SCOPE_RX.finditer(w)}
    if not hits:
        return r
    scope = "internal" if hits & {"内部", "内部员工", "internal"} else "external"
    words = tuple(w for w in r.words if not _SCOPE_RX.fullmatch(w))
    rest = " ".join(w for w in r.rest.split() if not _SCOPE_RX.fullmatch(w))
    site = "" if _SCOPE_RX.fullmatch(r.site or "") else r.site
    return dataclasses.replace(r, scope=scope, words=words, rest=rest, site=site)

# ---- colloquial wording -> the canonical command words -------------------------------------------------------------------
# People do not write commands, they talk: "7725550001 不干了", "帮他开通看板权限", "把他转去 LDJ-M88", "刚才弄错了". Each rule rewrites
# one way of saying it into the words the router already understands, BEFORE routing. Only the first matching rule of a group
# applies; a number / organisation / post in the sentence is kept as written. NUM = a phone / employee number (any length).
_NUM = r"(?P<n>\+?\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})"
_ORG = r"(?P<o>[A-Za-z][\w.\-]*(?:\s*-\s*[A-Za-z0-9]+)?)"
_COLLOQUIAL: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), r) for p, r in [
    # --- 离职 / 在职 -----------------------------------------------------------------------------------------------------
    (r"(?:不干了|不做了|不想干了|辞职了?|辞了|走人了?|被开了|被开除了?|被炒了?|炒了|被解雇了?|解雇了?|离开公司了?|不在公司了?|已经走了|离岗了?)", "离职"),
    (r"(?:回来上班了?|回来干了?|回来工作了?|重新入职了?|重新上班了?|重回公司|返岗了?|回岗了?|复岗了?|重新上岗了?|继续上班|又来上班了?)", "在职"),
    (r"(?:has\s+quit|have\s+quit|left\s+the\s+company|is\s+gone|was\s+let\s+go|got\s+fired|was\s+fired|is\s+no\s+longer\s+(?:with\s+us|working|here|at\s+the\s+company)|no\s+longer\s+works?)", "离职"),
    (r"(?:is\s+back(?:\s+at\s+work)?|came\s+back|returned\s+to\s+work|is\s+back\s+on\s+the\s+team|was\s+rehired)", "在职"),
    (r"(?:can\s+you\s+|could\s+you\s+|please\s+)?(?:check\s+on|look\s+at|look\s+into|tell\s+me\s+about|what(?:'s| is)\s+the\s+status\s+of|pull\s+up)\s+", "查 "),
    (r"take\s+(?P<n>\S+)\s+off\s+", r"移除 \g<n> "),
    (r"(?:can\s+you\s+|could\s+you\s+|please\s+)?check\s+(?=[+\d(]|gl\d)", "查 "),
    # --- 重置密码 --------------------------------------------------------------------------------------------------------
    (r"(?:密码忘了|忘了密码|忘记了?密码|密码忘记了?|密码不对|登不上|登不进去?|登录不了|登陆不了|登不了|进不去系统|不能登录|无法登录|can'?t\s*log\s*in|cannot\s*log\s*in|locked\s*out|forgot(?:ten)?\s*(?:the\s*|his\s*|her\s*)?password)", "重置密码"),
    # --- 查询：问一个号码是什么人 / 在哪 / 什么岗位 ----------------------------------------------------------------------
    (r"(?:是哪个站点的?|在哪个站点|属于哪个站点|是哪个组织的?|在哪个组织|什么岗位|啥岗位|什么角色|什么身份|有什么权限|有啥权限|什么权限|现在是什么状态|什么状态)", "是谁"),
    # --- 换车队 ----------------------------------------------------------------------------------------------------------
    (r"现在归\s*(?P<o>\S+?)\s*管", r"换到 \g<o>"),
    (r"(?:挪到|挪去|改去|改到|转去|调去|划到|划入|归到|归入)", "换到"),
    (r"(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*去\s*(?P<o>[A-Za-z][\w.\-]*(?:\s*-\s*[A-Za-z0-9]+)?)\s*(?:车队|站点)?\s*$", r"\g<n> 换到 \g<o>"),
    # --- 加岗位 ----------------------------------------------------------------------------------------------------------
    (r"(?:让|安排|派|叫)\s*(?P<n>\S+?)\s*(?:去|到|在)\s*(?P<o>\S+)\s*(?:当|做|担任|任|作为|干)\s*(?P<p>.+)", r"添加 \g<n> \g<o> \g<p>"),
    (r"(?P<n>\S+?)\s*(?:要|想)?在\s*(?P<o>\S+)\s*(?:当|做|担任|任|作为|干)\s*(?P<p>.+)", r"添加 \g<n> \g<o> \g<p>"),
    (r"给\s*(?P<n>\S+?)\s*(?:再)?加个?\s*(?P<o>\S+?)\s*的\s*(?P<p>.+)", r"添加 \g<n> \g<o> \g<p>"),
    (r"(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*入\s*(?P<o>[A-Za-z][\w.\-]*)\s+(?P<p>.+)", r"添加 \g<n> \g<o> \g<p>"),
    # --- 移除岗位 --------------------------------------------------------------------------------------------------------
    (r"踢出\s*(?P<n>\S+)\s+(?P<r>.+)", r"移除 \g<n> \g<r>"),
    (r"(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*(?:不在|离开|退出|不做|不干|不当|不再做|不再在)\s*(?P<r>.+?)\s*(?:了|啦)?\s*$", r"移除 \g<n> \g<r>"),
    # --- 菜单权限 --------------------------------------------------------------------------------------------------------
    (r"(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*(?:要用|想用|想看|要看|需要用?|缺|没有|没得|看不到|打不开|用不了|不能用|看不了)\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)?\s*$", r"加菜单权限 \g<n> \g<m>"),
    (r"把\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)?\s*(?:给|开给|授权给)\s*(?P<n>\S+?)\s*$", r"加菜单权限 \g<n> \g<m>"),
    (r"(?:把)?\s*(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*的?\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)\s*(?:收了|收回|收掉|去掉|取消|删掉|关了|关掉|撤了|撤掉)\s*$", r"减菜单权限 \g<n> \g<m>"),
    (r"(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*不(?:要|用|需要)\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)\s*了?\s*$", r"减菜单权限 \g<n> \g<m>"),
    (r"(?:取消|收回|撤销|回收)\s*(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*的\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)?\s*$", r"减菜单权限 \g<n> \g<m>"),
    (r"(?:收回|回收)\s*(?P<n>\d[\d\-().]{4,20}|[Gg][A-Za-z]\d{4,9})\s*(?P<m>[^\s，。,;；]+?)(?:权限|功能|菜单)\s*$", r"减菜单权限 \g<n> \g<m>"),
    # --- 改手机号 --------------------------------------------------------------------------------------------------------
    (r"(?:把\s*)?(?P<a>\d[\d\-().]{6,20})\s*(?:的)?\s*(?:换号了?|换了号码?|号码换成|手机号换成|手机号改成|号码改成|改成|换成|新号码是|新号是|新号码|新号)\s*[:：,，]?\s*(?:新号码?(?:是|为)?\s*)?(?P<b>\d[\d\-().]{6,20})\s*$", r"改手机号 \g<a> \g<b>"),
    # --- 多人派送 --------------------------------------------------------------------------------------------------------
    (r"(?P<n>\d[\d\-().]{4,20})\s*(?:要|想|能|可以|可不可以|能不能|需要)?\s*(?:开|打开|开启|开通)\s*多人派送(?:吗|么|不)?\s*$", r"开通多人派送 \g<n>"),
    (r"(?P<n>\d[\d\-().]{4,20})\s*(?:能|可以)\s*多人派送\s*(?:吗|么)\s*$", r"开通多人派送 \g<n>"),
    # --- 撤回上一步 ------------------------------------------------------------------------------------------------------
    (r"^\s*(?:刚才|刚刚|上一步|上次)?(?:那个|那条|的)?\s*(?:改错了?|弄错了?|搞错了?|做错了?|点错了?|办错了?)[\s，,。]*(?:撤销|撤回|回退|恢复|还原|退回|取消)?(?:一下)?\s*$", "撤回"),
    (r"^\s*(?:撤销|回退|还原|恢复)(?:一下)?(?:刚才|上一步|上次|刚刚)(?:的|那个)?(?:修改|操作|更改)?\s*$", "撤回"),
    # --- 创建账号 --------------------------------------------------------------------------------------------------------
    (r"(?:来个|来了个|新来个|新来了个|招了个|招了一个|新招了个|新招了一个|要开个|开个)\s*(?:新)?\s*临时(?:工|员工)(?:的)?(?:账号|账户)?", "新增临时工"),
    (r"^\s*新(?:来的?|招的?)?\s*(?:司机|外部员工).{0,6}(?:账号|账户)\s*$", "新增司机"),
    (r"(?:来个|来了个|新来个|新来了个|招了个|招了一个|新招了个|新招了一个|要开个|开个)\s*(?:新)?\s*(?:司机|外部员工)(?:的)?(?:账号|账户)?(?:要开账号)?", "新增司机"),
]]


# Questions about DMS tasks / waybills (改任务的派送方, 为什么不能修改, a TASK number ...) are not something this bot does: they must never be read as a
# phone number / password reset / anything else, and the bot stays silent. Real commands (离职 / 添加 / 重置密码 ...) in the same message still win.
_OFF_TOPIC = re.compile(r"(?<![A-Za-z])TASK[\s_-]?[\d*]{4,}|任务\s*(?:号|单)|派送方|派送商|运单|面单|\bwaybill\b|\btracking\b|\bPOD\b", re.I)
_OWN_VERB = re.compile(r"离职|在职|复职|重置密码|重置\s*\d|添加|新增|移除|加权限|减权限|加菜单|换车队|转车队|撤回|查询|创建|批量|多人派送|改手机号|reset|resign|add\b|remove\b", re.I)


def off_topic(text: str) -> bool:
    """A message about tasks / waybills / delivery parties with none of this bot's own command words in it."""
    return bool(_OFF_TOPIC.search(text)) and not _OWN_VERB.search(text)


def _colloquial(text: str) -> str:
    """Rewrite colloquial Chinese / English wording into canonical command words (see _COLLOQUIAL). Text that matches no rule is
    returned unchanged, so every command that already worked keeps working. A leading @mention is kept out of the matching."""
    lead = re.match(r"(?:\s*@\S+)+\s*", text)
    head, body = (text[:lead.end()], text[lead.end():]) if lead else ("", text)
    for rx, repl in _COLLOQUIAL:
        if rx.search(body):
            new = rx.sub(repl, body, count=1)
            if new != body:
                return head + new
    return text


def route_raw(text: str) -> Route | None:
    if off_topic(strip_mentions(text)):
        return None
    text = _colloquial(text)
    text = _MAILTO.sub(r"\1", text)
    m = _EMAIL.search(text)
    email = m.group().lower() if m else ""
    if m:                                   # keep the email's digits out of phone extraction
        text = text[:m.start()] + " " + text[m.end():]
    t = re.sub(r"[把将给为对帮替](?=[+\d(])", " ", _squash(strip_mentions(text)))      # "把7725550001加到…": the 把 glued to a number
    t = re.sub(r"(\d{7,})(?=[\u4e00-\u9fff])", r"\1 ", t)                    # "帮7725550001开通…": a long number stuck to Chinese words
    t = re.sub(r"(?<=[\u4e00-\u9fff])(\d{7,})", r" \1", t)
    if _BULK_RESIGN.search(t):                                   # "批量离职 组织=EWR Sorting Management 姓名开头=EWR"
        org, pre = _BULK_ORG.search(t), _BULK_PREFIX.search(t)
        kind = "正式员工" if re.search(r"正式(?:员工)?", t) else "临时工" if re.search(r"临时(?:工|员工)", t) else ""
        return Route(BULK_RESIGN, None, dry="试运行" in t or bool(re.search(r"\bdry\b", t, re.I)),
                     site=org.group(1).strip() if org else "", rest=pre.group(1).strip() if pre else "", words=(kind,) if kind else ())
    if _EXT_CREATE_BARE.match(t):
        return Route(CREATE_EXT, None)
    em = _EMP_CREATE.search(t)
    if em:                                                       # "创建内部员工 GU700043 7725550001 DFW01 <岗位> <部门>": a regular employee, name + mailbox from HR
        dry_ = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
        ws = re.sub(r"试运行|\bdry\b", " ", t[:em.start()] + " " + t[em.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job = next((_unwrap(w).upper() for w in ws if re.fullmatch(r"[A-Za-z]{2}\d{4,9}", _unwrap(w))), "")
        rest = tuple(w for w in ws if not _phone_word(w) and not re.fullmatch(r"[A-Za-z]{2}\d{4,9}", _unwrap(w)) and not _is_filler(w))
        return Route(CREATE_EMP, phones[0] if phones else None, dry=dry_, phones=phones, job=job, words=rest)
    t = _TEMP_CREATE.sub(" 创建 ", t)                                                # 新增临时工 = 创建 (an account), not a post
    if _MENU_WORD.match(t):
        return Route(MENU_CMD, None)
    if _HELP_WORD.match(t):
        return Route(HELP_CMD, None)
    rm = _RECALL_MSG_WORD.match(t)
    if rm:                                  # "撤回消息 [3]": delete the bot's own messages; NOT the DMS undo below
        return Route(RECALL_MSG, None, count=int(rm.group(1) or 0))
    blines = [l for l in re.split(r"[\r\n]+", strip_mentions(text)) if l.strip()]
    if len(blines) > 1:                     # "添加 Driver AUS-DOM 7372…\n添加 Driver AUS-DOM 7379…": every line is its own add / remove
        subs = [route(l) for l in blines]
        if all(x and x.feature in (FLEET, FLEET_REMOVE) and (x.phone or x.job) and len(x.phones) <= 1 and x.words for x in subs):
            return Route(FLEET_BATCH, subs[0].phone, dry=any(x.dry for x in subs),      # a line may name the person by 员工ID / 工号 too
                         batch=tuple(("remove" if x.feature == FLEET_REMOVE else "add", x.phone or x.job, x.words) for x in subs))
    if _DSP_WORD.search(t) and _BELONG_WORD.search(t) and not (
            _ADD_WORD.search(t) or _REMOVE_WORD.search(t) or _REPLACE_WORD.search(t) or _SWAP_WORD.search(t)
            or _CREATE_WORD.search(t) or _CREATE_EXT_WORD.search(t) or _GRANT_WORD.search(t)):
        ws = re.sub(r"[,，、;；?？]", " ", t).split()               # "what DSP do 7622379191 belong to ?" / "7622379191 属于哪个DSP"
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job, _rest = _pull_job(ws, phones)
        if not phones and not job and (glued := extract_phone_digits(t)):          # "7622379191属于哪个DSP": the number is glued to the words
            phones = (glued,)
        if phones or job:
            return Route(QUERY, phones[0] if phones else None, phones=phones, job=job, dsp=True)
    nq = _NAME_QUERY.match(strip_mentions(text)) or _PLAIN_NAME.match(strip_mentions(text)) or _CJK_NAME.match(strip_mentions(text))
    if nq:                                  # "查名字 John Smith" / "find name John Smith": an external driver by full name
        n = " ".join(re.sub(r"试运行|\bdry\b", " ", nq.group("n"), flags=re.I).split())
        return Route(QUERY, None, name=n)
    if _MULTI_WORD.search(t):               # "开通多人派送 <手机号>" / "关闭多人派送 <手机号>": before 取消… (undo) and 开通… (create)
        off, on = _MULTI_OFF.search(t), _MULTI_ON.search(t)
        if off or on:
            to = "0" if off and (not on or off.start() < on.start()) else "1"
            rest = re.sub(r"试运行|\bdry\b", " ", _MULTI_WORD.sub(" ", t), flags=re.I)
            many_lines = _multi_targets(t) if re.search(r"[\r\n]", t) else ()
            if len(many_lines) > 1:             # one person per line: a batch (phone wins over employee number on a line)
                return Route(MULTI, many_lines[0][0], status=to, targets=many_lines, job="",
                             dry="试运行" in t or bool(re.search(r"\bdry\b", t, re.I)))
            words = [w for w in re.split(r"[\s,，、;；]+", rest) if w]
            ph = [d for w in words if (d := _phone_word(w))]
            jobs = [] if ph else list(dict.fromkeys(j for w in words if (j := _job_word(w))))   # a phone wins over an employee number
            # more than one employee number is carried in `phones` too, so the bot's "one number at a time" check refuses it
            many = tuple(dict.fromkeys(ph)) if ph else (tuple(jobs) if len(jobs) > 1 else ())
            return Route(MULTI, ph[0] if ph else None, status=to, phones=many, job=jobs[0] if len(jobs) == 1 else "",
                         dry="试运行" in t or bool(re.search(r"\bdry\b", t, re.I)))
    if _GRANT_RM_WORD.search(t):            # "减权限 <号码…> <菜单名>" / "remove menu …": before 撤销…, which would be the DMS undo
        words = re.sub(r"试运行|\bdry\b", " ", _GRANT_RM_WORD.sub(" ", t, count=1), flags=re.I)
        words = re.sub(r"[,，、;；]", " ", words).split()
        who = lambda w: _phone_word(w) or _job_word(w) or _any_number_word(w)   # noqa: E731
        phones = tuple(dict.fromkeys(d for w in words if (d := who(w))))
        plain = tuple(w for w in words if not who(w) and w not in _FILLER)
        return Route(GRANT, None, dry="试运行" in t or bool(re.search(r"\bdry\b", t, re.I)), rest=" ".join(plain), phones=phones, words=plain, remove=True)
    u = _UNDO_WORD.match(t)
    if u:                                   # "撤回 7725550001" / "撤回" (= my own last change); only at the start
        return Route(UNDO, extract_phone_digits(t[u.end():]))
    tail = re.fullmatch(r"\s*(\+?[\d\-\s().]{7,}?)\s*(?:撤回|撤销|回滚|undo|rollback|revert)\s*", t, re.I)
    if tail:                                # "7725550001 撤回": the word may also come last, but only after a bare number
        return Route(UNDO, extract_phone_digits(tail.group(1)))
    dry = "试运行" in t or bool(re.search(r"\bdry\b", t, re.I))
    df = _DRIVER_FIRST_WORD.search(t)
    if df:                                        # "driver置顶 7725550001 LDJ-M88"
        ws = re.sub(r"试运行|\bdry\b", " ", t[:df.start()] + " " + t[df.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job, ws = _pull_job(ws, phones)
        return Route(DRIVER_FIRST, phones[0] if phones else None, dry=dry, phones=phones, job=job,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and not _is_filler(w)
                                 and w.casefold() not in {"driver", "司机"}))
    sw = _SWAP_WORD.search(t)
    if sw and sw.group().strip().lower() == "to" and (_ADD_WORD.search(t) or _REMOVE_WORD.search(t)):
        sw = None                                  # "添加 <号码> to LDJ-M88": a bare "to" is only a swap when no add / remove word is there
    if sw and not _CREATE_WORD.search(t):         # "换车队 <手机号> LDJ-M88": the new 车队; the old one is looked up
        ws = re.sub(r"试运行|\bdry\b", " ", t[:sw.start()] + " " + t[sw.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job, ws = _pull_job(ws, phones)
        return Route(FLEET_SWAP, phones[0] if phones else None, dry=dry, phones=phones, job=job,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and not _is_filler(w)
                                 and w.casefold() not in {"到", "去", "为", "成", "to"}))
    if _CREATE_EXT_WORD.search(t):            # always the card: name / phone / mailbox / fleet are typed there, the post is picked
        return Route(CREATE_EXT, None, dry=dry)
    c = _CREATE_WORD.search(t)
    if c:                                     # "创建 TAL-AMG Station Sorter NE Team 7725550001 a@gmail.com", any order
        ws = re.sub(r"试运行|\bdry\b", " ", t[:c.start()] + " " + t[c.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        return Route(CREATE, phones[0] if phones else None, dry=dry, phones=phones, email=email,
                     words=tuple(w for w in ws if not _phone_word(w) and w not in _FILLER and w.casefold() not in _CREATE_FILLER))
    g = _GRANT_WORD.search(t)
    if g:
        words = re.sub(r"试运行|\bdry\b", " ", t[:g.start()] + " " + t[g.end():], flags=re.I).split()
        words = [w for w in re.sub(r"[,，、;；]", " ", " ".join(words)).split()]
        who = lambda w: _phone_word(w) or _job_word(w) or _any_number_word(w)   # noqa: E731  (phone / employee number / any other number)
        phones = tuple(dict.fromkeys(d for w in words if (d := who(w))))
        plain = tuple(x for x in (re.sub(r"权限$", "", w) or w for w in words if not who(w) and w.casefold() != "dms")
                      if x not in _FILLER and x.casefold() not in _FILLER_EN)   # site / system / menu words, any order (the service sorts them out); "DMS" is only this system's name; "看板权限" -> "看板"
        if phones:                                # "加权限 站点PDA 站点签入 7725550001 7725550002"
            return Route(GRANT, None, dry=dry, rest=" ".join(plain), phones=phones, words=plain,
                         menu_only=bool(re.search(r"菜单|功能|menu|function", g.group(), re.I)))
        return Route(GRANT, None, dry=dry, site=words[0] if words else "", rest=" ".join(words[1:]), words=plain,
                     menu_only=bool(re.search(r"菜单|功能|menu|function", g.group(), re.I)))
    cap_m = _CAPTCHA_WORD.search(t)
    if cap_m:
        code_m = re.search(r"\d{3,8}", t)
        return Route(CHANGE_PHONE_CONFIRM, None, captcha=code_m.group() if code_m else "")
    cp_m = _CHANGE_PHONE_WORD.search(t)
    if cp_m:
        before, after = t[:cp_m.start()], t[cp_m.end():]
        old, new = _old_new(before, after)
        return Route(CHANGE_PHONE, old or extract_phone_digits(before), dry=dry,
                     new_phone=new or extract_phone_digits(after))
    if _REPLACE_WORD.search(t) or (_REMOVE_WORD.search(t) and _ADD_WORD.search(t)):
        return _compound(t, dry)                  # several post changes in one message
    rm = _REMOVE_WORD.search(t)
    if rm:                                        # "移出 <手机号> LDJ-M88 [driver]", any order
        ws = re.sub(r"试运行|\bdry\b", " ", t[:rm.start()] + " " + t[rm.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job, ws = _pull_job(ws, phones)
        return Route(FLEET_REMOVE, phones[0] if phones else None, dry=dry, phones=phones, job=job,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and not _is_filler(w)))
    a = _ADD_WORD.search(t)
    if a:                                         # "添加 <手机号> LDJ-M88 Driver", any order
        ws = re.sub(r"试运行|\bdry\b", " ", t[:a.start()] + " " + t[a.end():], flags=re.I)
        ws = re.sub(r"[,，、;；]", " ", ws).split()
        phones = tuple(dict.fromkeys(d for w in ws if (d := _phone_word(w))))
        job, ws = _pull_job(ws, phones)
        return Route(FLEET, phones[0] if phones else None, dry=dry, phones=phones, job=job,
                     words=tuple(_trim_suffix(w) for w in ws if not _phone_word(w) and not _is_filler(w)))
    reset = bool(_RESET_WORD.search(t))
    left = bool(_LEFT_WORD.search(t))
    active = bool(_ACTIVE_WORD.search(t))
    if left and active:                            # "账号被停用了，帮忙恢复": the words describe the state, the verb says the goal
        goal = _GOAL.search(t)
        if goal:
            zh, en_active, en_left = goal.groups()
            left, active = (zh == "离职", zh != "离职") if zh else (bool(en_left), bool(en_active))
        elif _STRONG_ACTIVE.search(t):
            left = False
    phone = extract_phone_digits(t)                # t: mentions stripped first, then spaced numbers squashed
    if phone is None and email:
        # "1121202600shijie@gofo.com" (no space): the mailbox regex swallowed the phone. Only peel the
        # digits off when no other phone exists, so a real mailbox that starts with digits is never cut.
        g = re.match(r"(\d{7,})(?=[a-z_])(.+)", email)
        if g:
            phone, email = g.group(1), g.group(2)
    tsf = re.sub(r"[查搜看](?=站点|车队)", " 查 ", t)
    if _SITE_FLEET_WORD.search(tsf) and not (_ADD_WORD.search(tsf) or _REMOVE_WORD.search(tsf) or _SWAP_WORD.search(tsf) or _GRANT_WORD.search(tsf)
                                              or _CREATE_WORD.search(tsf) or _CREATE_EXT_WORD.search(tsf) or _MULTI_WORD.search(tsf)) \
            and not extract_phone_digits(tsf):
        rest_ = _SITE_FLEET_JUNK.sub(" ", tsf)
        sw = tuple(w for w in rest_.split() if not _is_filler(w))
        if sw and len(sw) <= 3:
            return Route(QUERY_SITE, None, words=sw)
    tq = re.sub(r"[查搜看](?=车队|组织|站点)", " 查 ", t)           # "查车队X": no space around the 查
    tq = re.sub(r"这个|那个|一下", " ", tq)
    if phone is None and not email and not (reset or left or active) and (
            (_ORG_WORD.search(tq) and (_QUERY_WORD.search(tq) or _EXIST_WORD.search(tq) or re.search(r"\bcheck\b", tq, re.I))) or _EXIST_WORD.search(tq)):
        names = _EXIST_WORD.sub(" ", _QUERY_WORD.sub(" ", _ORG_WORD.sub(" ", tq)))
        words = tuple(w for w in re.sub(r"[,，、;；?？]", " ", names).split()
                      if w.casefold() not in ("is", "there", "a", "the", "check"))
        if words:
            return Route(QUERY_ORG, None, words=words)
    if reset and not (left or active) and not email and (phone is None or len(re.sub(r"\D", "", phone)) not in (10, 11)):
        job = next((w for w in re.split(r"[\s,，、;；]+", t) if re.fullmatch(r"(?:gl\d{4,9}|\d{6,9})", w, re.I)), "")
        if job:                                                      # "reset 512951" / "重置 工号 GL700509"
            return Route(RESET, None, dry=dry, kind_hint=INTERNAL, job=job.upper())
    if reset and not (left or active):
        hint = (INTERNAL if "内部" in t or re.search(r"\binternal\b", t, re.I) else
                EXTERNAL if "外部" in t or re.search(r"\bexternal\b", t, re.I) else None)
        return Route(RESET, phone, dry=dry, kind_hint=hint, email=email)
    if not reset and left != active and _QUESTION.search(t) and not _ACT_VERB.search(t):
        return Route(QUERY, phone)                  # "他现在是在职吗" / "is he still active?" asks, it does not change anything
    if not reset and left != active:
        toks = [w for w in re.split(r"[\s,，、;；]+", strip_mentions(text)) if w]
        many = tuple(dict.fromkeys(x for w in toks if (x := _phone_word(w) or _job_word(w))))
        if len(many) > 1:                           # "开除 7725550001, 7725550002" / one per line: several people, one card
            return Route(STATUS, many[0], status=LEFT if left else ACTIVE, dry=dry, targets=tuple((None, x) for x in many))
        job = ""
        if phone is None or len(re.sub(r"\D", "", phone)) not in (10, 11):    # "离职 502423": a driver's employee number (员工ID) instead of the phone
            job, _rest = _pull_job(re.split(r"[\s,，、;；]+", t), ())
            if job:
                phone = None
        return Route(STATUS, phone, status=LEFT if left else ACTIVE, dry=dry, job=job)
    if not reset and not left and not active and _QUERY_WORD.search(t):
        if _MASKED.search(t):                                        # a masked number is not a phone number
            return Route(QUERY, None)
        many = _multi_targets(text) if re.search(r"[\r\n]", text) else ()
        if len(many) > 1:                                            # "查\n<号码>\n<号码>": one lookup per line
            return Route(QUERY, many[0][0], job=many[0][1], targets=many)
        job = ""
        if phone is None or len(re.sub(r"\D", "", phone)) not in (10, 11):
            job = _job_in(t)
        if phone is None and not job and not email:
            code = re.search(r"(?<![\w-])[A-Za-z]{2,5}-[A-Za-z0-9]{2,}(?![\w-])", t)
            if code:                                                 # "find GRR-EAJ": a 站点-车队 name with no 车队 word
                return Route(QUERY_ORG, None, words=(code.group(0),))
        return Route(QUERY, phone, job=job)                          # "查 700001" = employee number (phone is the fallback)
    if not (reset or left or active) and not _MASKED.search(t) and (
            _WHO_WORD.search(t) or (not re.search(r"[\r\n]", text) and len(t.split()) == 1
                                    and re.fullmatch(r"[+\-().,，]*\d[\d+\-().]{5,}", t.strip()))):
        job = ""                                   # asking about a number ("这个是谁", "who is …") or sending just a number
        if phone is None or len(re.sub(r"\D", "", phone)) not in (10, 11):
            job = _job_in(t)
        if phone or job:
            return Route(QUERY, phone, job=job)
    if not (reset or left or active) and re.search(r"[\r\n]", text):      # nothing but numbers, one per line = look them up
        lines = [l for l in re.split(r"[\r\n]+", strip_mentions(text)) if l.strip()]
        many = _multi_targets(text)
        if len(many) > 1 and len(many) == len(lines) and all(re.fullmatch(r"[\s\d()+\-.GLgl]+", l) for l in lines):
            return Route(QUERY, many[0][0], job=many[0][1], targets=many)
    return None
