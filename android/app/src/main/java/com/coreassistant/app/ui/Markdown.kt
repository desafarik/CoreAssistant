package com.coreassistant.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** Markdown blocks: what the assistant actually writes (headings, lists, tables, code, quotes). */
sealed interface MdBlock {
    data class Para(val text: String) : MdBlock
    data class Heading(val level: Int, val text: String) : MdBlock
    data class Item(val marker: String, val text: String, val indent: Int) : MdBlock
    data class Code(val text: String) : MdBlock
    data class Quote(val text: String) : MdBlock
    data class Table(val rows: List<List<String>>) : MdBlock
    data object Rule : MdBlock
}

fun parseMd(src: String): List<MdBlock> {
    val out = mutableListOf<MdBlock>()
    val lines = src.replace("\r", "").lines()
    var i = 0
    val para = StringBuilder()
    fun flush() { if (para.isNotBlank()) out += MdBlock.Para(para.toString().trim()); para.clear() }
    while (i < lines.size) {
        val raw = lines[i]
        val line = raw.trimEnd()
        val t = line.trim()
        when {
            t.startsWith("```") -> {
                flush()
                val code = StringBuilder()
                i++
                while (i < lines.size && !lines[i].trim().startsWith("```")) { code.appendLine(lines[i]); i++ }
                out += MdBlock.Code(code.toString().trimEnd())
            }
            t.isEmpty() -> flush()
            Regex("^#{1,6}\\s").containsMatchIn(t) -> {
                flush(); val lvl = t.takeWhile { it == '#' }.length
                out += MdBlock.Heading(lvl, t.drop(lvl).trim())
            }
            Regex("^([-*_]\\s*){3,}$").matches(t) -> { flush(); out += MdBlock.Rule }
            t.startsWith("|") && t.count { it == '|' } >= 2 -> {
                flush()
                val rows = mutableListOf<List<String>>()
                while (i < lines.size && lines[i].trim().startsWith("|")) {
                    val cells = lines[i].trim().trim('|').split("|").map { it.trim() }
                    if (!cells.all { Regex("^:?-{2,}:?$").matches(it) }) rows += cells
                    i++
                }
                out += MdBlock.Table(rows); continue
            }
            Regex("^\\s*([-*+•]|\\d{1,3}[.)])\\s+").containsMatchIn(line) -> {
                flush()
                val m = Regex("^(\\s*)([-*+•]|\\d{1,3}[.)])\\s+(.*)$").find(line)!!
                val marker = m.groupValues[2].let { if (it[0].isDigit()) it.trimEnd(')').trimEnd('.') + "." else "•" }
                out += MdBlock.Item(marker, m.groupValues[3], m.groupValues[1].length / 2)
            }
            t.startsWith(">") -> { flush(); out += MdBlock.Quote(t.trimStart('>').trim()) }
            else -> { if (para.isNotEmpty()) para.append('\n'); para.append(t) }
        }
        i++
    }
    flush()
    return out
}

fun inline(text: String, link: Color, code: Color): AnnotatedString = buildAnnotatedString {
    val re = Regex("\\*\\*(.+?)\\*\\*|__(.+?)__|(?<![*\\w])\\*(?!\\s)(.+?)(?<!\\s)\\*(?![*\\w])|`([^`]+)`|\\[([^\\]]+)]\\((https?://[^)\\s]+)\\)|(https?://[^\\s)]+)")
    var pos = 0
    for (m in re.findAll(text)) {
        append(text.substring(pos, m.range.first))
        val g = m.groups
        when {
            g[1] != null -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append(g[1]!!.value) }
            g[2] != null -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append(g[2]!!.value) }
            g[3] != null -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { append(g[3]!!.value) }
            g[4] != null -> withStyle(SpanStyle(fontFamily = FontFamily.Monospace, background = code, fontSize = 14.sp)) {
                append(" " + g[4]!!.value + " ")
            }
            else -> {
                val url = g[6]?.value ?: g[7]!!.value
                val label = g[5]?.value ?: url.removePrefix("https://").removePrefix("http://").take(40)
                withLink(LinkAnnotation.Url(url, TextLinkStyles(SpanStyle(color = link, textDecoration = TextDecoration.Underline)))) {
                    append(label)
                }
            }
        }
        pos = m.range.last + 1
    }
    append(text.substring(pos))
}

@Composable
fun Markdown(text: String, color: Color, modifier: Modifier = Modifier) {
    val s = MaterialTheme.colorScheme
    val typo = MaterialTheme.typography
    val codeBg = color.copy(alpha = 0.10f)
    val link = if (color == s.onPrimary) color else s.primary
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        for (b in parseMd(text)) when (b) {
            is MdBlock.Para -> Text(inline(b.text, link, codeBg), style = typo.bodyLarge, color = color)
            is MdBlock.Heading -> Text(inline(b.text, link, codeBg), color = color,
                style = if (b.level <= 2) typo.titleLarge else typo.titleMedium,
                modifier = Modifier.padding(top = 4.dp))
            is MdBlock.Item -> Row(Modifier.padding(start = (b.indent * 14).dp)) {
                Text(b.marker, style = typo.bodyLarge, color = color.copy(alpha = 0.7f), modifier = Modifier.width(22.dp))
                Text(inline(b.text, link, codeBg), style = typo.bodyLarge, color = color)
            }
            is MdBlock.Code -> Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(codeBg)
                .horizontalScroll(rememberScrollState()).padding(10.dp)) {
                Text(b.text, fontFamily = FontFamily.Monospace, fontSize = 13.sp, color = color, softWrap = false)
            }
            is MdBlock.Quote -> Row {
                Box(Modifier.width(3.dp).padding(vertical = 2.dp).background(s.primary, RoundedCornerShape(2.dp)))
                Text(inline(b.text, link, codeBg), style = typo.bodyLarge, color = color.copy(alpha = 0.85f),
                    modifier = Modifier.padding(start = 10.dp))
            }
            is MdBlock.Table -> MdTable(b.rows, color)
            MdBlock.Rule -> Box(Modifier.fillMaxWidth().padding(vertical = 4.dp).background(color.copy(alpha = 0.2f)).padding(0.5.dp))
        }
    }
}

@Composable
private fun MdTable(rows: List<List<String>>, color: Color) {
    if (rows.isEmpty()) return
    val cols = rows.maxOf { it.size }
    val line = color.copy(alpha = 0.18f)
    Box(Modifier.clip(RoundedCornerShape(10.dp)).border(1.dp, line, RoundedCornerShape(10.dp))
        .horizontalScroll(rememberScrollState())) {
        Column {
            rows.forEachIndexed { r, row ->
                Row(Modifier.background(if (r == 0) line else Color.Transparent)) {
                    for (c in 0 until cols) {
                        Text(row.getOrElse(c) { "" }, color = color, fontSize = 14.sp,
                            fontWeight = if (r == 0) FontWeight.SemiBold else FontWeight.Normal,
                            modifier = Modifier.width(140.dp).padding(horizontal = 10.dp, vertical = 7.dp))
                    }
                }
            }
        }
    }
}
