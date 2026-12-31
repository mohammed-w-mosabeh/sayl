package io.github.mohammed_w_mosabeh.sayl.helper.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val Light = lightColorScheme(
    primary = Color(0xFF007AB8),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFDFEEF7),
    onPrimaryContainer = Color(0xFF00344F),
)

private val Dark = darkColorScheme(
    primary = Color(0xFF5BBDF0),
    onPrimary = Color(0xFF00344F),
    primaryContainer = Color(0xFF0B3A54),
    onPrimaryContainer = Color(0xFFD0EBFB),
)

@Composable
fun SaylTheme(content: @Composable () -> Unit) =
    MaterialTheme(colorScheme = if (isSystemInDarkTheme()) Dark else Light, content = content)
