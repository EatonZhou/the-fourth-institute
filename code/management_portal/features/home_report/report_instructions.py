"""Browser operations owned by a persistent report and its fixed revisions."""
from management_portal.hatg.declarations import FIXED, On, P, R

from management_portal.tools.tool_contracts import ToolDeclaration

REPORT = R("report_id", description="汇报 ID")
REVISION = R("revision", "integer", minimum=1)
EXPECTED = R("expected_revision", "integer", minimum=1)
QUALITY = P("quality", enum=("low", "medium", "high"))

def _operation(name, description, args, result, *, mutates=False):
    identified = REPORT in args
    return ToolDeclaration(
        name=name, tool="home_report", discovery_group="application", description=description,
        decides=(On("report_id", "report"),) if identified else FIXED, target="report_id" if identified else "",
        parameters=(*args, P("lineage_id", description="Resident 调用时核验所属 Lineage")),
        result=result, mutates=mutates,
    )


MEDIA = (R("media", "any", "固定修订与档位的状态；尚无记录时为 null。"),)
NEW_REVISION = (R("revision", "integer", replay=True), R("reference", "object", "新修订的引用"))

DECLARATIONS = (
    _operation("GetReportByOrigin", "按调用者的既有来源绑定打开固定汇报。", (R("origin_key", max_length=200),),
               (R("report", "object"),)),
    _operation("ValidateReportSources", "复核固定版本的来源访问与变化。", (REPORT, REVISION), (R("validation", "object"),)),
    _operation("RefreshReportRevision", "按当前版本生成新修订，高质量修订提交独立审核。",
               (REPORT, EXPECTED, QUALITY, P("content", "object")), NEW_REVISION, mutates=True),
    _operation("AttachReportPresentation", "在指定当前版本导入有权读取的 PPT 并返回新修订。",
               (REPORT, EXPECTED, R("address", max_length=2048)), NEW_REVISION, mutates=True),
    _operation("SubmitReportReview", "提交固定汇报或其高质量视频的独立审核。", (REPORT, REVISION, P("video", "boolean")),
               (R("review", "object"),), mutates=True),
    _operation("GetReportMedia", "读取固定汇报修订某一视频档位的状态。", (REPORT, REVISION, QUALITY), MEDIA),
    _operation("StartReportMedia", "为固定汇报修订生成视频或发起分镜创作。",
               (REPORT, REVISION, QUALITY, P("retry", "boolean")), MEDIA, mutates=True),
    _operation("CancelReportMedia", "取消固定汇报修订指定档位的媒体任务。", (REPORT, REVISION, QUALITY), MEDIA, mutates=True),
)
