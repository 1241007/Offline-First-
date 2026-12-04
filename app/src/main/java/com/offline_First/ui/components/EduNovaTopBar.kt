package com.offline_First.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentWidth
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.DpOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.offline_First.R
import com.offline_First.ui.theme.EduNovaBorder
import com.offline_First.ui.theme.EduNovaPrimary
import com.offline_First.ui.theme.EduNovaSurface

/**
 * Shared top navigation header for EduNova primary tabs (Home, Courses, Subjects).
 * Ensures consistent branding, spacing, and action controls across Student and General modes.
 */
@Composable
fun EduNovaTopBar(
    onSearch: () -> Unit,
    onNotifications: () -> Unit,
    onProfile: () -> Unit,
    modifier: Modifier = Modifier,
    isLoggedIn: Boolean = true,
    showLoginWhenLoggedOut: Boolean = false,
    showProfileMenu: Boolean = false,
    onLogin: () -> Unit = {},
    onOpenMyLearning: () -> Unit = {},
    onOpenSettings: () -> Unit = {},
    onLanguageSelected: (String) -> Unit = {},
    onLogout: () -> Unit = {}
) {
    var menuExpanded by remember { mutableStateOf(false) }
    var languageDialogVisible by remember { mutableStateOf(false) }
    val ink = MaterialTheme.colorScheme.onBackground

    Box(modifier = modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            // Logo & Brand Name
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(34.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(EduNovaPrimary),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = "E",
                        color = Color.White,
                        fontWeight = FontWeight.Black,
                        fontSize = 19.sp
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "Edu",
                        color = ink,
                        fontWeight = FontWeight.Bold,
                        fontSize = 20.sp,
                        letterSpacing = (-0.3).sp
                    )
                    Text(
                        text = "Nova",
                        color = EduNovaPrimary,
                        fontWeight = FontWeight.Bold,
                        fontSize = 20.sp,
                        letterSpacing = (-0.3).sp
                    )
                }
            }

            // Right Action Icons
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Surface(
                    onClick = onSearch,
                    shape = RoundedCornerShape(11.dp),
                    color = EduNovaSurface,
                    border = BorderStroke(1.dp, EduNovaBorder),
                    modifier = Modifier
                        .size(40.dp)
                        .semantics { contentDescription = "Search" }
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Icon(
                            imageVector = Icons.Default.Search,
                            contentDescription = null,
                            tint = ink,
                            modifier = Modifier.size(19.dp)
                        )
                    }
                }

                Surface(
                    onClick = onNotifications,
                    shape = RoundedCornerShape(11.dp),
                    color = EduNovaSurface,
                    border = BorderStroke(1.dp, EduNovaBorder),
                    modifier = Modifier
                        .size(40.dp)
                        .semantics { contentDescription = "Notifications" }
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Icon(
                            imageVector = Icons.Default.Notifications,
                            contentDescription = null,
                            tint = ink,
                            modifier = Modifier.size(19.dp)
                        )
                        Box(
                            modifier = Modifier
                                .align(Alignment.TopEnd)
                                .padding(top = 9.dp, end = 9.dp)
                                .size(7.dp)
                                .clip(CircleShape)
                                .background(EduNovaPrimary)
                        )
                    }
                }

                if (showLoginWhenLoggedOut && !isLoggedIn) {
                    OutlinedButton(
                        onClick = onLogin,
                        shape = RoundedCornerShape(11.dp),
                        contentPadding = PaddingValues(horizontal = 13.dp, vertical = 0.dp),
                        border = BorderStroke(1.dp, EduNovaBorder),
                        colors = ButtonDefaults.outlinedButtonColors(
                            containerColor = EduNovaSurface,
                            contentColor = ink
                        ),
                        modifier = Modifier
                            .height(40.dp)
                            .semantics { contentDescription = "Log in to EduNova" }
                    ) {
                        Text("Login", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                    }
                } else {
                    Surface(
                        onClick = {
                            if (showProfileMenu) {
                                menuExpanded = true
                            } else {
                                onProfile()
                            }
                        },
                        shape = CircleShape,
                        color = EduNovaSurface,
                        border = BorderStroke(1.dp, EduNovaBorder),
                        modifier = Modifier
                            .size(40.dp)
                            .semantics { contentDescription = "Open profile" }
                    ) {
                        Image(
                            painter = painterResource(R.drawable.avatar_placeholder),
                            contentDescription = "Profile",
                            modifier = Modifier
                                .fillMaxSize()
                                .clip(CircleShape)
                        )
                    }
                }
            }
        }

        if (showProfileMenu && isLoggedIn) {
            DropdownMenu(
                expanded = menuExpanded,
                onDismissRequest = { menuExpanded = false },
                modifier = Modifier
                    .wrapContentWidth(Alignment.End)
                    .align(Alignment.TopEnd),
                offset = DpOffset(x = (-8).dp, y = 8.dp)
            ) {
                DropdownMenuItem(
                    text = { Text("Profile") },
                    onClick = { menuExpanded = false; onProfile() }
                )
                DropdownMenuItem(
                    text = { Text("My Learning") },
                    onClick = { menuExpanded = false; onOpenMyLearning() }
                )
                DropdownMenuItem(
                    text = { Text("Settings") },
                    onClick = { menuExpanded = false; onOpenSettings() }
                )
                DropdownMenuItem(
                    text = { Text("Language") },
                    onClick = { menuExpanded = false; languageDialogVisible = true }
                )
                DropdownMenuItem(
                    text = { Text("Log out") },
                    onClick = { menuExpanded = false; onLogout() }
                )
            }
        }
    }

    if (languageDialogVisible) {
        AlertDialog(
            onDismissRequest = { languageDialogVisible = false },
            title = { Text("Choose language", fontWeight = FontWeight.Bold) },
            text = {
                Column {
                    listOf("English", "Hindi", "Marathi").forEach { language ->
                        TextButton(
                            onClick = {
                                onLanguageSelected(language)
                                languageDialogVisible = false
                            },
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text(language, modifier = Modifier.fillMaxWidth())
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { languageDialogVisible = false }) {
                    Text("Close")
                }
            },
            shape = RoundedCornerShape(16.dp),
            containerColor = EduNovaSurface
        )
    }
}
