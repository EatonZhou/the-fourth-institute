"""Format Weixin messages and reminder excerpts without dispatching commands."""
import re


def _link(match):
    label, target = match.group(1), match.group(2).strip()
    # The Weixin client renders Markdown links; a Portal-relative address cannot be opened on the phone.
    return match.group(0) if re.match(r'(?i)https?://', target) else label


def filter_markdown(text):
    # Protect both fenced and inline code from prose transformations.
    parts = re.split(r'(```[\s\S]*?```|`[^`\n]+`)', text)
    for index in range(0, len(parts), 2):
        value = re.sub(r'(?m)^#{5,6}\s+', '', parts[index])
        value = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', value)
        value = re.sub(r'\[([^\]]+)\]\(([^)\s]+)\)', _link, value)
        parts[index] = re.sub(r'~~(.*?)~~', r'\1', value)
    return ''.join(parts)


_LIST = re.compile(r'^\s{0,3}([-*+]|\d{1,3}[.)])\s')
_TABLE = re.compile(r'^\s*\|')
_TABLE_RULE = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$')


def _cells(line):
    return [cell.strip() for cell in line.strip().strip('|').split('|')]


def _table_as_list(rows):
    """A table of three or more columns as one block per row; wide tables are hard to read on a phone."""
    header = _cells(rows[0])
    if len(header) < 3:
        return rows
    out = []
    for number, row in enumerate(rows[2:], 1):
        cells = _cells(row)
        if out:
            out.append('')
        out.append(f'**{cells[0]}**' if cells and cells[0] else f'**第 {number} 行**')
        out.extend(f'- {name}：{value}' for name, value in zip(header[1:], cells[1:]) if value)
    return out


def _kind(line, in_list):
    if _LIST.match(line) or (in_list and re.match(r'^(\s{2,}|\t)\S', line)):
        return 'list'
    if _TABLE.match(line):
        return 'table'
    if line.lstrip().startswith('>'):
        return 'quote'
    return 'text'


def _layout(lines):
    """Separate blocks with a blank line.

    The Weixin client renders Markdown, where a single line break joins lines into
    one paragraph: a title runs into the first sentence, and a sentence after a
    list or quote is drawn inside it.  Lines of one list, table or quote stay together.
    """
    out, previous, in_list = [], None, False
    for line in lines:
        if not line.strip():
            if out and out[-1] != '':
                out.append('')
            previous = None
            continue
        kind = _kind(line, in_list)
        in_list = kind == 'list'
        if previous and not (kind == previous and kind in {'list', 'table', 'quote'}) and out[-1] != '':
            out.append('')
        out.append(line)
        previous = kind
    return out


def format_text(text):
    """Weixin layout of Markdown text; fenced code is kept verbatim."""
    blocks = re.split(r'(?m)(^```[^\n]*\n[\s\S]*?^```[ \t]*$)', filter_markdown(str(text or '')))
    out = []
    for index, block in enumerate(blocks):
        if index % 2:
            if out and out[-1] != '':
                out.append('')
            out.extend(block.split('\n'))
            out.append('')
            continue
        lines, prose = block.split('\n'), []
        position = 0
        while position < len(lines):
            line = lines[position]
            if _TABLE.match(line) and position + 1 < len(lines) and _TABLE_RULE.match(lines[position + 1]):
                end = position + 2
                while end < len(lines) and _TABLE.match(lines[end]):
                    end += 1
                table = _table_as_list(lines[position:end])
                prose.extend(table if table is lines[position:end] else ['', *table, ''])
                position = end
                continue
            prose.append(line)
            position += 1
        out.extend(_layout(prose))
    while out and out[-1] == '':
        out.pop()
    while out and out[0] == '':
        out.pop(0)
    return '\n'.join(out)


def without_links(text):
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    return re.sub(r'(?i)https?://[^\s<>\u3000]+', '[链接]', text)


def notification_text(items, *, total=None, summary=True):
    """Visible source excerpts exist only in this in-memory outgoing message."""
    from .quote_text import quote_text

    total = len(items) if total is None else total
    lines = [f'🔔 Portal 有 {total} 件事需要你查看'] if total > 1 else []
    for item in items[:5]:
        title = ' '.join(str(item['title']).split())[:100].replace('*', '')
        if item['category'] == 'mention':
            author = ' '.join(str(item.get('author') or '').split()).replace('*', '')[:100]
            lines.append(f'🔔 **{author}** 在 **{title}** 里 @了你')
            lines.append(item.get('excerpt') or '')
            if not summary:
                lines.append('引用这条消息回复，会以你的名义发到聊天室')
        else:
            lines.append(f'❓ **{title}** 在等你回答')
            questions = item['questions']
            for index, question in enumerate(questions[:3], 1):
                visible = ' '.join(without_links(quote_text(question['title'])).split())
                excerpt = visible[:120] + ('…' if len(visible) > 120 else '')
                lines.append(f'{index}. ' + ('待批准：' if item['kind'] == 'approval' else '') + excerpt)
                if question.get('options'):
                    lines.append('选项：' + '；'.join(f'{number}. {option}' for number, option in enumerate(question['options'], 1)))
            if len(questions) > 3:
                lines.append(f'另有 {len(questions) - 3} 个问题')
            if item.get('requires_authorization'):
                lines.append('这个问题要授权，请回 Portal 回答。')
            elif summary or len(questions) > 3:
                lines.append('问题较多，请回 Portal 回答。')
            elif item['kind'] == 'approval':
                lines.append('引用这条消息回答：回复“同意”或“拒绝”。')
            elif len(questions) > 1:
                lines.append('引用这条消息回答：每行一个“问题序号 答案”，例如“1 选项文字”。')
            else:
                lines.append('引用这条消息回答：回复选项序号或文字，例如“1”。')
    if total > len(items):
        lines.append(f'另有 {total - len(items)} 项待发送，将继续分批提醒。')
    if summary:
        lines.append('这是汇总提醒，请回 Portal 回复，或引用对应的单条 @ 提醒。')
    # Source excerpts and display names may themselves contain links. Keep their
    # labels, but reminders never include a clickable URL (ordinary replies do).
    return format_text(without_links('\n'.join(lines)))
