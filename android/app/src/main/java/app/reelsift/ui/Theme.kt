package app.reelsift.ui

import androidx.compose.animation.core.FiniteAnimationSpec
import androidx.compose.animation.core.spring
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialExpressiveTheme
import androidx.compose.material3.MotionScheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.view.WindowInsetsControllerCompat
import app.reelsift.R

/*
 * The look of the Obsi apps by the same author (obsi-core ui/Theme.kt), so they feel like one family:
 * the "Obsidian" palette, every surface mixed from the background toward the text, Bricolage for titles
 * and Atkinson Hyperlegible for reading.
 */

private val Accent = Color(0xFFA88BFA)
private val AccentLight = Color(0xFF7F5AF0)
private val BgDark = Color(0xFF1B1A1F)
private val TextDark = Color(0xFFE4E1EC)
private val BgLight = Color(0xFFF8F7FB)
private val TextLight = Color(0xFF1D1B24)

/** The four looks: light, dark, OLED (true black), or auto (follows the phone). */
val Modes = listOf("auto" to "Auto", "light" to "Light", "dark" to "Dark", "oled" to "OLED")

/** The window background before Compose draws, so the app never flashes white. Also used by the WebView. */
fun backgroundFor(mode: String): Color = when (mode) {
    "light" -> BgLight
    "oled" -> Color.Black
    else -> BgDark
}

fun buildScheme(mode: String): ColorScheme {
    val dark = mode != "light"
    val accent = if (dark) Accent else AccentLight
    val bg = backgroundFor(mode)
    val text = if (dark) TextDark else TextLight
    fun mix(t: Float) = lerp(bg, text, t)
    val oled = mode == "oled"
    return if (dark) darkColorScheme(
        primary = accent, onPrimary = Color(0xFF1A1512),
        primaryContainer = lerp(bg, accent, 0.28f), onPrimaryContainer = lerp(accent, text, 0.55f),
        secondary = lerp(text, bg, 0.35f), onSecondary = bg,
        secondaryContainer = mix(0.14f), onSecondaryContainer = text,
        tertiary = Color(0xFFF2C14E), onTertiary = Color(0xFF241A00),
        background = bg, onBackground = text, surface = bg, onSurface = text,
        surfaceVariant = mix(0.12f), onSurfaceVariant = lerp(text, bg, 0.3f),
        surfaceContainerLowest = lerp(bg, Color.Black, 0.35f),
        // On true black the same step is too faint to see, so panels lift a little more.
        surfaceContainerLow = mix(if (oled) 0.07f else 0.04f),
        surfaceContainer = mix(if (oled) 0.11f else 0.07f),
        surfaceContainerHigh = mix(if (oled) 0.15f else 0.1f),
        surfaceContainerHighest = mix(if (oled) 0.19f else 0.14f),
        outline = mix(0.45f), outlineVariant = mix(0.2f),
        error = Color(0xFFFF8A80), onError = Color(0xFF3B0A06),
        inverseSurface = text, inverseOnSurface = bg, inversePrimary = AccentLight,
    ) else lightColorScheme(
        primary = accent, onPrimary = Color.White,
        primaryContainer = lerp(bg, accent, 0.22f), onPrimaryContainer = lerp(accent, text, 0.6f),
        secondary = lerp(text, bg, 0.3f), onSecondary = bg,
        secondaryContainer = mix(0.1f), onSecondaryContainer = text,
        tertiary = Color(0xFF8A6500), onTertiary = Color.White,
        background = bg, onBackground = text, surface = bg, onSurface = text,
        surfaceVariant = mix(0.09f), onSurfaceVariant = lerp(text, bg, 0.25f),
        surfaceContainerLowest = Color.White,
        surfaceContainerLow = mix(0.03f), surfaceContainer = mix(0.055f),
        surfaceContainerHigh = mix(0.08f), surfaceContainerHighest = mix(0.11f),
        outline = mix(0.5f), outlineVariant = mix(0.18f),
        error = Color(0xFFB3261E), onError = Color.White,
        inverseSurface = text, inverseOnSurface = bg, inversePrimary = Accent,
    )
}

private fun variable(res: Int, weights: List<Int>) = FontFamily(
    weights.map { w -> Font(res, FontWeight(w), FontStyle.Normal, variationSettings = FontVariation.Settings(FontWeight(w), FontStyle.Normal)) },
)

val DisplayFont = variable(R.font.bricolage, listOf(300, 400, 500, 600, 700, 800))
val SansFont = FontFamily(
    Font(R.font.atkinson_regular, FontWeight.Normal),
    Font(R.font.atkinson_regular, FontWeight.Medium),
    Font(R.font.atkinson_bold, FontWeight.SemiBold),
    Font(R.font.atkinson_bold, FontWeight.Bold),
)

private fun TextStyle.with(f: FontFamily) = copy(fontFamily = f)

private fun typography(): Typography {
    val d = Typography()
    return d.copy(
        displayLarge = d.displayLarge.with(DisplayFont), displayMedium = d.displayMedium.with(DisplayFont), displaySmall = d.displaySmall.with(DisplayFont),
        headlineLarge = d.headlineLarge.with(DisplayFont), headlineMedium = d.headlineMedium.with(DisplayFont), headlineSmall = d.headlineSmall.with(DisplayFont),
        titleLarge = d.titleLarge.with(DisplayFont), titleMedium = d.titleMedium.with(DisplayFont), titleSmall = d.titleSmall.with(DisplayFont),
        bodyLarge = d.bodyLarge.with(SansFont), bodyMedium = d.bodyMedium.with(SansFont), bodySmall = d.bodySmall.with(SansFont),
        labelLarge = d.labelLarge.with(DisplayFont), labelMedium = d.labelMedium.with(DisplayFont), labelSmall = d.labelSmall.with(DisplayFont),
    )
}

/** How bouncy our own animations are: the Obsi "lively" spring. */
fun <T> lively(): FiniteAnimationSpec<T> = spring(0.62f, 380f)

/** The mode in use: auto becomes light or dark from the phone. */
@Composable
fun resolvedMode(setting: String): String =
    if (setting in listOf("light", "dark", "oled")) setting else if (isSystemInDarkTheme()) "dark" else "light"

@Composable
fun ReelsiftTheme(appearance: String, content: @Composable () -> Unit) {
    val mode = resolvedMode(appearance)
    // The clock and the phone's buttons follow the app's theme, not the phone's.
    val view = LocalView.current
    if (!view.isInEditMode) SideEffect {
        var c = view.context
        while (c is android.content.ContextWrapper && c !is android.app.Activity) c = c.baseContext
        (c as? android.app.Activity)?.window?.let { w ->
            val bars = WindowInsetsControllerCompat(w, view)
            bars.isAppearanceLightStatusBars = mode == "light"
            bars.isAppearanceLightNavigationBars = mode == "light"
        }
    }
    MaterialExpressiveTheme(
        colorScheme = buildScheme(mode),
        motionScheme = MotionScheme.expressive(),
        shapes = Shapes(
            extraSmall = RoundedCornerShape(6.dp), small = RoundedCornerShape(10.dp), medium = RoundedCornerShape(16.dp),
            large = RoundedCornerShape(24.dp), extraLarge = RoundedCornerShape(34.dp),
        ),
        typography = typography(),
        content = content,
    )
}
