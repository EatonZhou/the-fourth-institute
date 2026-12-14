"""Browser operations owned by a persistent report and its fixed revisions."""
from management_portal.hatg.declarations import FIXED, On, P, R

from management_portal.tools.tool_contracts import ToolDeclaration

REPORT = R("report_id", description="汇报 ID")
REVISION = R("revision", "integer", "当前对象的修订版本", minimum=1)
EXPECTED = R("expected_revision", "integer", "提交修改依据的版本，已变化时报告冲突", minimum=1)
QUALITY = P("quality", description="媒体生成或汇报修订的质量档位", enum=("low", "medium", "high"))

def _operation(name, description, args, result, *, mutates=False):
    identified = REPORT in args
    return ToolDeclaration(
        name=name, tool="home_report", discovery_group="application", description=description,
        decides=(On("report_id", "report"),) if identified else FIXED, target="report_id" if identified else "",
        parameters=(*args, P("lineage_id", description="Resident 调用时核验所属 Lineage")),
        result=result, mutates=mutates,
    )


MEDIA = (R("media", "any", "固定修订与档位的状态；尚无记录时为 null。"),)
NEW_REVISION = (R("revision", "integer", "当前对象的修订版本", replay=True), R("reference", "object", "新修订的引用"))

PACKAGE = (R("address", description="已登记的解释包或演示文件资源地址", max_length=2048), P("sha256", description="可选，指定已有固定版本，省略时按清单地址读取当前版本", max_length=64))
REFERENCE = (R("reference", "object", "固定版本的汇报引用"),
             R("report_id", description="已登记的汇报", replay=True),
             R("revision", "integer", "固定修订版本", replay=True))

DECLARATIONS = (
    _operation("ResolveExplanationReport", "解析固定解释包对应的可读汇报版本。", PACKAGE, REFERENCE),
    _operation("RegisterExplanationReport", "为固定解释包登记汇报并返回版本引用。", PACKAGE, REFERENCE, mutates=True),
    _operation("GetReportByOrigin", "按调用者的既有来源绑定打开固定汇报。", (R("origin_key", description="打开汇报的来源绑定键", max_length=200),),
               (R("report", "object", "命中来源绑定的固定汇报记录"),)),
    _operation("ValidateReportSources", "复核固定版本的来源访问与变化。", (REPORT, REVISION), (R("validation", "object", "逐项复核来源的可读性与变化结果"),)),
    _operation("RefreshReportRevision", "按当前版本生成新修订，高质量修订提交独立审核。",
               (REPORT, EXPECTED, QUALITY, P("content", "object", "生成修订使用的结构化汇报内容")), NEW_REVISION, mutates=True),
    _operation("AttachReportPresentation", "在指定当前版本导入有权读取的 PPT 并返回新修订。",
               (REPORT, EXPECTED, R("address", description="已登记的解释包或演示文件资源地址", max_length=2048)), NEW_REVISION, mutates=True),
    _operation("SubmitReportReview", "提交固定汇报或其高质量视频的独立审核。", (REPORT, REVISION, P("video", "boolean", "是否审核该固定版本的视频")),
               (R("review", "object", "已提交的独立审核记录"),), mutates=True),
    _operation("GetReportMedia", "读取固定汇报修订某一视频档位的状态。", (REPORT, REVISION, QUALITY), MEDIA),
    _operation("StartReportMedia", "为固定汇报修订生成视频或发起分镜创作。",
               (REPORT, REVISION, QUALITY, P("retry", "boolean", "是否重试该档位的媒体生成")), MEDIA, mutates=True),
    _operation("CancelReportMedia", "取消固定汇报修订指定档位的媒体任务。", (REPORT, REVISION, QUALITY), MEDIA, mutates=True),
)
