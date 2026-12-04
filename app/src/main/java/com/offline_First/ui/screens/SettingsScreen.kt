package com.offline_First.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.offline_First.domain.model.EducationMode
import com.offline_First.ui.theme.EduNovaBorder
import com.offline_First.ui.theme.EduNovaPrimary
import com.offline_First.ui.theme.EduNovaSurface

private val supportedLanguages = listOf("English", "Hindi", "Marathi")

@Composable
fun SettingsScreen(
    onBack: () -> Unit = {},
    onOpenProfile: () -> Unit = {},
    language: String = "English",
    onLanguageSelected: (String) -> Unit = {},
    educationMode: EducationMode = EducationMode.GENERAL,
    onEducationModeChanged: (EducationMode) -> Unit = {}
) {
    var notifications by rememberSaveable { mutableStateOf(true) }
    var darkTheme by rememberSaveable { mutableStateOf(false) }
    var languageMenuExpanded by rememberSaveable { mutableStateOf(false) }
    val languages = supportedLanguages

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        topBar = {
            Row(
                modifier = Modifier.statusBarsPadding(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
                Text("Settings", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            }
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(padding)
                .padding(horizontal = 20.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            SettingsSection("ACCOUNT") {
                SettingsRow("Profile", "Manage your personal information", onOpenProfile)
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                SettingsRow("Change Password", "Password changes are demo-only") {}
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                LanguageRow(language, languageMenuExpanded, { languageMenuExpanded = true }, {
                    languageMenuExpanded = false
                    onLanguageSelected(it)
                }, languages)
            }
            SettingsSection("PREFERENCES") {
                ToggleRow(
                    title = "School Mode (Class 9–12)",
                    subtitle = if (educationMode == EducationMode.SCHOOL) "CBSE Class 9–12 subjects & exams" else "General college & skills courses",
                    checked = educationMode == EducationMode.SCHOOL,
                    onCheckedChange = { isSchool ->
                        onEducationModeChanged(if (isSchool) EducationMode.SCHOOL else EducationMode.GENERAL)
                    }
                )
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                ToggleRow("Notifications", "Receive learning reminders", notifications) { notifications = it }
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                ToggleRow("Theme / Appearance", "Use dark appearance", darkTheme) { darkTheme = it }
            }
            SettingsSection("APP") {
                SettingsRow("About EduNova", "A focused learning experience") {}
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                SettingsRow("Help & Support", "Support resources are being prepared") {}
                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                SettingsRow("Privacy / Terms", "Review demo policies") {}
            }
        }
    }
}

@Composable
private fun SettingsSection(title: String, content: @Composable ColumnScope.() -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            text = title,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 4.dp)
        )
        Surface(
            shape = RoundedCornerShape(16.dp),
            color = EduNovaSurface,
            border = BorderStroke(1.dp, EduNovaBorder),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(content = content)
        }
    }
}

@Composable
private fun SettingsRow(title: String, subtitle: String, onClick: () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp)
    ) {
        Text(title, color = MaterialTheme.colorScheme.onSurface, fontWeight = FontWeight.Medium)
        Text(subtitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun ToggleRow(title: String, subtitle: String, checked: Boolean, onCheckedChange: (Boolean) -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, color = MaterialTheme.colorScheme.onSurface, fontWeight = FontWeight.Medium)
            Text(subtitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Switch(checked = checked, onCheckedChange = onCheckedChange)
    }
}

@Composable
private fun LanguageRow(
    language: String,
    expanded: Boolean,
    onExpand: () -> Unit,
    onSelect: (String) -> Unit,
    languages: List<String>
) {
    Column {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(onClick = onExpand)
                .padding(horizontal = 16.dp, vertical = 14.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("Language", color = MaterialTheme.colorScheme.onSurface, fontWeight = FontWeight.Medium)
                Text(language, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Text("Choose", color = EduNovaPrimary, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.labelLarge)
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { onSelect(language) }) {
            languages.forEach { option ->
                DropdownMenuItem(
                    text = { Text(option) },
                    onClick = { onSelect(option) }
                )
            }
        }
    }
}
