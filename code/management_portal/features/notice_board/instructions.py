"""notice_board tool capability declarations, executed by Portal Web."""
from __future__ import annotations

from dataclasses import replace
from management_portal.tools.tool_contracts import ToolDeclaration as D

from management_portal.hatg.declarations import FIXED, On, P, R

CATEGORIES = {"discussion": "公共讨论"}


def _d(name, decides, description, parameters=(), result=(), *, mutates=False, target="", any_of=()):
    return D(name=name, category="discussion", owner="web", tool="notice_board", description=description, discovery_group="application",
             parameters=tuple(parameters), result=tuple(replace(item, replay=True) if mutates else item for item in result), mutates=mutates, target=target,
             decides=decides, any_of=any_of)


ON_POST = (On("post_id", "notice"),)


POST_CATEGORIES = ("bug", "request", "release", "chat", "other")
POST = R("post", "object", "帖子全文：post_id、标题、分类、作者、正文、置顶与精华状态、notification_revision 与全部回复")

DECLARATIONS = (
    _d("ListNoticeMentionUsers", FIXED, "列出公告板可提及的已登记人名，包含未启用登录的人员。",
       parameters=(P("lineage_id", description="Resident 调用时核验所属 Lineage"),),
       result=(R("names", "array", "可用于 @ 提及的人员 ID"),)),
    _d("ListPosts", FIXED, "列出帖子摘要，并标明调用者尚未读到的帖子。", (
        P("category", description="只列出这一分类的帖子；省略时列出全部", enum=POST_CATEGORIES),
    ), (
        R("posts", "array", "帖子摘要，置顶、精华在前，再按最近活动排序；每项 post_id、title、category、author、reply_count、"
          "pinned、featured、unread、notification_revision 等，不含正文"),
        R("post_count", "integer", "列出的帖子数"), R("featured_count", "integer", "其中精华帖数"),
        R("unread_count", "integer", "其中调用者未读的帖子数"),
    )),
    _d("GetPost", ON_POST, "读取一篇帖子、它的全部回复和调用者可执行的操作。", (R("post_id", description="要读取的帖子"),), (
        POST, R("replies", "array", "全部回复：reply_id、author、content、created_at、floor、can_delete"),
        R("notification_revision", "integer", "帖子的通知版本，每有回复加一；作 UpdatePostReadVersion 的读到版本，也是帖子的 expected_version"),
        R("permissions", "object", "调用者可执行的操作：can_edit、can_delete"),
    ), target="post_id"),
    _d("CreatePost", FIXED, "发布一篇新帖子，作者的已读位置同时设为当前版本。", (
        R("title", description="帖子标题", max_length=120),
        R("category", description="分类：bug Bug、request 需求、release Portal Release News、chat 闲谈、other 其他",
          enum=POST_CATEGORIES),
        R("content", description="帖子正文", max_length=30000),
    ), (POST,), mutates=True),
    _d("UpdatePost", ON_POST, "由作者修改帖子的标题、分类或正文。", (
        R("post_id", description="要修改的帖子"), R("changes", "object", "title、category、content"),
    ), (POST,), mutates=True, target="post_id"),
    _d("DeletePost", ON_POST, "由作者删除帖子，同时删除其全部回复和已读记录。", (R("post_id", description="要删除的帖子"),),
       (R("post_id", description="被删除的帖子"),), mutates=True, target="post_id"),
    _d("CreateReply", ON_POST, "回复一篇帖子，帖子的通知版本加一。", (
        R("post_id", description="要回复的帖子"), R("content", description="回复正文", max_length=8000),
    ), (R("reply", "object", "新回复：reply_id、author、content、created_at"),
        R("notification_revision", "integer", "回复后帖子的通知版本")), mutates=True, target="post_id"),
    _d("DeleteReply", FIXED, "由回复作者删除自己的回复。", (
        R("post_id", description="回复所在的帖子"), R("reply_id", description="要删除的回复"),
    ), (POST,), mutates=True, target="post_id"),
    _d("UpdatePostMarks", FIXED, "设置或取消帖子的置顶和精华标记；未提供的标记不变。", (
        R("post_id", description="要更新标记的帖子"),
        P("pinned", "boolean", "true 置顶，false 取消置顶"),
        P("featured", "boolean", "true 设为精华，false 取消精华"),
    ), (POST,), mutates=True, target="post_id", any_of=("pinned", "featured")),
    _d("SetPostUnread", ON_POST, "把调用者的帖子阅读状态退回到最新回复之前。", (
        R("post_id", description="要标为未读的帖子"),
    ), (R("read_revision", "integer", "调用者在这篇帖子上保存的已读版本", replay=True),
        R("unread_count", "integer", "调用者在全部帖子中仍未读的帖子数", replay=True)), mutates=True, target="post_id"),
    _d("UpdatePostReadVersion", ON_POST, "把帖子标为读到指定版本。", (
        R("post_id", description="要标记的帖子"),
        P("notification_revision", "integer", "读到的版本，取 GetPost 返回的 notification_revision；省略时为当前版本",
          minimum=0),
    ), (R("read_revision", "integer", "调用者在这篇帖子上保存的已读版本", replay=True),
        R("unread_count", "integer", "调用者在全部帖子中仍未读的帖子数", replay=True)), mutates=True, target="post_id"),
)
