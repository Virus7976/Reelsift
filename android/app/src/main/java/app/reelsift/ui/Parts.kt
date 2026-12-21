package app.reelsift.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.PriorityHigh
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

/*
 * The parts every screen is built from, the same as obsi-core's (ui/Design.kt, SettingsParts.kt, Choices.kt).
 * Calm and grouped: colour only marks the one thing that needs you; facts are grey.
 */

object Space {
    val xs = 4.dp
    val s = 8.dp
    val m = 12.dp
    val l = 16.dp
    val xl = 24.dp
    val xxl = 32.dp
    /** The side margin of every screen. */
    val gutter = 16.dp
    /** The space between two groups of rows. */
    val groupGap = 20.dp
}

object Radius {
    val group = 24.dp
    val tile = 16.dp
}

/** The gap between two rows of one group. The page shows through it. */
val RowGap = 2.dp

const val Tabular = "tnum"

/** The big title at the top of a main screen. */
@Composable
fun ScreenTitle(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier.padding(horizontal = Space.xs), style = MaterialTheme.typography.headlineLarge.copy(fontWeight = FontWeight.Bold), maxLines = 1)
}

/** A label, then a rounded group of rows, then an optional quiet footer line. */
@Composable
fun Section(title: String?, modifier: Modifier = Modifier, footer: String? = null, content: @Composable ColumnScope.() -> Unit) {
    Column(modifier.fillMaxWidth().padding(vertical = Space.s)) {
        if (title != null) Row(Modifier.fillMaxWidth().heightIn(min = 36.dp).padding(start = Space.xs), verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        GroupCard(content = content)
        if (footer != null) Text(
            footer, Modifier.padding(start = Space.xs, end = Space.xs, top = Space.s),
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** A rounded group of rows. The rows are joined by a thin gap in the page colour. */
@Composable
fun GroupCard(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Surface(shape = RoundedCornerShape(Radius.group), color = MaterialTheme.colorScheme.surface, modifier = modifier.fillMaxWidth()) {
        Column(verticalArrangement = Arrangement.spacedBy(RowGap), content = content)
    }
}

/** One row: an icon, the name, a grey line under it, the value now at the right, and an optional control. */
@Composable
fun ListRow(
    title: String,
    subtitle: String? = null,
    icon: ImageVector? = null,
    titleColor: Color = Color.Unspecified,
    mono: Boolean = false,
    value: String? = null,
    onClick: (() -> Unit)? = null,
    trailing: (@Composable RowScope.() -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    Row(
        Modifier.fillMaxWidth().background(scheme.surfaceContainer).heightIn(min = 56.dp)
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(start = Space.l, end = if (trailing != null) Space.s else Space.l, top = 10.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) {
            Icon(icon, null, Modifier.size(24.dp), tint = if (titleColor != Color.Unspecified) titleColor else scheme.onSurface)
            Spacer(Modifier.width(Space.l))
        }
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, color = titleColor, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (!subtitle.isNullOrEmpty()) Text(
                subtitle, maxLines = 3, overflow = TextOverflow.Ellipsis,
                style = if (mono) MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace) else MaterialTheme.typography.bodyMedium,
                color = scheme.onSurfaceVariant,
            )
        }
        if (value != null) Text(
            value, Modifier.padding(start = Space.m, end = if (trailing != null) Space.s else 0.dp),
            style = MaterialTheme.typography.bodyLarge.copy(fontFeatureSettings = Tabular), color = scheme.onSurfaceVariant, maxLines = 1,
        )
        trailing?.invoke(this)
    }
}

enum class PillTone { Main, Quiet, Danger }

/** The one action of a screen or sheet: full width, 52dp, fully round. Main is inverse colours. */
@Composable
fun PillButton(text: String, onClick: () -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true, tone: PillTone = PillTone.Main) {
    val scheme = MaterialTheme.colorScheme
    val (bg, fg) = when (tone) {
        PillTone.Main -> scheme.onSurface to scheme.surface
        PillTone.Quiet -> scheme.surfaceContainerHighest to scheme.onSurface
        PillTone.Danger -> scheme.error to scheme.onError
    }
    Surface(
        onClick = onClick, enabled = enabled, shape = CircleShape,
        color = if (enabled) bg else scheme.onSurface.copy(alpha = 0.12f),
        contentColor = if (enabled) fg else scheme.onSurface.copy(alpha = 0.38f),
        modifier = modifier.fillMaxWidth().heightIn(min = 52.dp),
    ) {
        Box(Modifier.padding(horizontal = Space.xl, vertical = Space.m), contentAlignment = Alignment.Center) {
            Text(text, style = MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.Medium))
        }
    }
}

/** The round button at the top of a screen: back, settings, upload. */
@Composable
fun RoundIconButton(icon: ImageVector, description: String, onClick: () -> Unit, modifier: Modifier = Modifier, dot: Boolean = false) {
    Box(modifier) {
        Surface(
            onClick = onClick, shape = CircleShape, color = MaterialTheme.colorScheme.surfaceContainerHigh,
            modifier = Modifier.size(48.dp).semantics { contentDescription = description },
        ) {
            Box(contentAlignment = Alignment.Center) { Icon(icon, null, Modifier.size(24.dp), tint = MaterialTheme.colorScheme.onSurface) }
        }
        if (dot) Box(Modifier.align(Alignment.TopEnd).padding(4.dp).size(10.dp).clip(CircleShape).background(MaterialTheme.colorScheme.primary))
    }
}

enum class NoticeTone { Warning, Info }

/** A soft card that says one thing to watch out for. */
@Composable
fun NoticeCard(text: String, modifier: Modifier = Modifier, tone: NoticeTone = NoticeTone.Warning) {
    val scheme = MaterialTheme.colorScheme
    val mark = if (tone == NoticeTone.Warning) scheme.error else scheme.primary
    Row(
        modifier.fillMaxWidth().clip(RoundedCornerShape(Radius.group))
            .background(mark.copy(alpha = 0.12f).compositeOver(scheme.surface)).padding(Space.l),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(24.dp).clip(CircleShape).background(mark.copy(alpha = 0.85f)), contentAlignment = Alignment.Center) {
            Icon(Icons.Rounded.PriorityHigh, null, Modifier.size(16.dp), tint = scheme.surface)
        }
        Spacer(Modifier.width(Space.m))
        Text(text, style = MaterialTheme.typography.bodyMedium, color = scheme.onSurface)
    }
}

/** One quiet centred line under a button: what happens next, or why. */
@Composable
fun Caption(text: String, modifier: Modifier = Modifier) {
    Text(
        text, modifier.fillMaxWidth().padding(top = Space.m, start = Space.l, end = Space.l),
        style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center,
    )
}

/** Plain grey text under a title. */
@Composable
fun Lead(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier.padding(horizontal = Space.xs), style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

/** A command to type on the computer, in a soft box, selectable. */
@Composable
fun CommandBox(text: String, modifier: Modifier = Modifier) {
    androidx.compose.foundation.text.selection.SelectionContainer {
        Text(
            text, modifier.fillMaxWidth().clip(RoundedCornerShape(Radius.tile)).background(MaterialTheme.colorScheme.surfaceContainer).padding(Space.l),
            style = MaterialTheme.typography.bodyLarge.copy(fontFamily = FontFamily.Monospace), color = MaterialTheme.colorScheme.onSurface,
        )
    }
}

@Composable
fun Gap(h: androidx.compose.ui.unit.Dp) = Spacer(Modifier.height(h))
