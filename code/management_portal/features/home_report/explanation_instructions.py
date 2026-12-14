"""Page operations on a fixed explanation package and its review rounds."""
from management_portal.hatg.declarations import FIXED, InstructionDeclaration, On, P, R


PACKAGE = (
    R("address", description="解释页 manifest 的 Workspace 文件地址", max_length=4096),
    R("sha256", description="manifest 的固定 SHA-256 摘要", max_length=64),
)
MEDIA = (*PACKAGE, P("quality", description="视频质量，省略时为 medium", enum=("low", "medium", "high")))
CURRENT = (PACKAGE[0], P("sha256", description="可选，指定已有固定版本", max_length=64))
REVIEW = (R("review_id", description="要操作的固定审核轮次", max_length=64),)


def operation(name, description, parameters, field, *, mutates=False):
    by_review = parameters == REVIEW
    return InstructionDeclaration(
        name=name, category="resource", owner="web", discovery_group="application",
        description=description, parameters=parameters, mutates=mutates,
        result=(R(field, "any", "业务状态。尚无记录时可为 null。同键重放重新鉴权并读取当前状态。"),),
        target="review_id" if by_review else "address",
        decides=FIXED if by_review else (On("address", "workspace"),),
    )


DECLARATIONS = (
    operation("GetExplanationMedia", "读取固定解释包指定档位的视频状态。", (*CURRENT, MEDIA[-1]), "media"),
    operation("StartExplanationMedia", "生成视频或向已绑定作者请求分镜。", MEDIA, "media", mutates=True),
    operation("CancelExplanationMedia", "原请求者取消指定档位的视频任务。", MEDIA, "media", mutates=True),
    operation("SubmitExplanationMediaReview", "提交或重试已生成视频的独立审核。", MEDIA, "media", mutates=True),
    operation("GetExplanationPageReview", "读取当前调用者可见的解释页审核状态。", CURRENT, "review"),
    operation("SubmitExplanationPageReview", "按清单地址提交 high 解释页，自动固定送审版本。",
              CURRENT, "review", mutates=True),
    operation("ResumeExplanationReview", "原请求者续接受阻的审核轮次。", REVIEW, "review", mutates=True),
    operation("CancelExplanationReview", "原请求者取消审核并关闭本轮交接。", REVIEW, "review", mutates=True),
)
