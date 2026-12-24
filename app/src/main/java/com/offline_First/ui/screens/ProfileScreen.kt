package com.offline_First.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.offline_First.domain.model.EducationMode
import com.offline_First.domain.model.UserProfile
import com.offline_First.ui.components.EduNovaFilterChip
import com.offline_First.ui.theme.EduNovaBorder
import com.offline_First.ui.theme.EduNovaSurface

@Composable
fun ProfileScreen(
    onBack: () -> Unit = {},
    onLanguage: () -> Unit = {},
    viewModel: ProfileViewModel = viewModel()
) {
    val uiState by viewModel.uiState.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }
    var name by rememberSaveable { mutableStateOf("") }
    var email by rememberSaveable { mutableStateOf("") }
    var mobile by rememberSaveable { mutableStateOf("") }
    var interests by rememberSaveable { mutableStateOf("") }
    var level by rememberSaveable { mutableStateOf("") }
    var educationMode by rememberSaveable { mutableStateOf(com.offline_First.domain.model.EducationMode.GENERAL) }
    var savedEducationMode by rememberSaveable { mutableStateOf(com.offline_First.domain.model.EducationMode.GENERAL) }
    var board by rememberSaveable { mutableStateOf("") }
    var classGrade by rememberSaveable { mutableStateOf("") }
    var subject by rememberSaveable { mutableStateOf("") }
    var preferredLanguage by rememberSaveable { mutableStateOf("en") }
    var editing by rememberSaveable { mutableStateOf(false) }
    var savedName by rememberSaveable { mutableStateOf("") }
    var savedEmail by rememberSaveable { mutableStateOf("") }
    var error by rememberSaveable { mutableStateOf<String?>(null) }

    LaunchedEffect(uiState.profile) {
        uiState.profile?.let { profile ->
            name = profile.fullName
            savedName = profile.fullName
            email = profile.email
            savedEmail = profile.email
            mobile = profile.mobile
            interests = profile.interests
            level = profile.level
            educationMode = profile.educationMode
            savedEducationMode = profile.educationMode
            board = profile.board.orEmpty()
            classGrade = profile.classGrade.orEmpty()
            subject = profile.subject.orEmpty()
            preferredLanguage = profile.preferredLanguage.ifBlank { "en" }
            editing = false
        }
    }
    LaunchedEffect(uiState.errorMessage) {
        uiState.errorMessage?.let {
            snackbarHostState.showSnackbar(it)
            viewModel.clearError()
        }
    }

    LaunchedEffect(uiState.saveSuccess) {
        if (uiState.saveSuccess) {
            snackbarHostState.showSnackbar("Profile updated successfully")
            viewModel.resetSaveSuccess()
        }
    }

    val primaryColor = MaterialTheme.colorScheme.primary
    val onSurfaceVariant = MaterialTheme.colorScheme.onSurfaceVariant

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            Row(
                modifier = Modifier.statusBarsPadding(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                }
                Text("Profile", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            }
        }
    ) { padding ->
        if (uiState.isLoading && uiState.profile == null) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding),
                contentAlignment = Alignment.Center
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    androidx.compose.material3.CircularProgressIndicator(color = primaryColor)
                    Text("Loading profile...", color = onSurfaceVariant)
                }
            }
        } else if (uiState.profile == null && uiState.errorMessage != null) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .padding(horizontal = 24.dp),
                contentAlignment = Alignment.Center
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(
                        uiState.errorMessage ?: "Unable to load profile.",
                        color = if (uiState.isProvisioning) primaryColor else MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Medium
                    )
                    Button(onClick = { viewModel.reload() }, colors = ButtonDefaults.buttonColors(containerColor = primaryColor)) {
                        Text("Retry")
                    }
                }
            }
        } else {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .verticalScroll(rememberScrollState())
                    .padding(padding)
                    .padding(horizontal = 20.dp)
                    .padding(bottom = 24.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp)
            ) {
                Surface(
                    modifier = Modifier
                        .size(76.dp)
                        .clip(CircleShape),
                    color = primaryColor
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Text(
                            savedName.firstOrNull()?.uppercase() ?: "E",
                            color = MaterialTheme.colorScheme.onPrimary,
                            style = MaterialTheme.typography.headlineMedium
                        )
                    }
                }
                Text(savedName.ifBlank { "User" }, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                Text(savedEmail, color = onSurfaceVariant)
                if (!editing) {
                    Surface(
                        shape = RoundedCornerShape(16.dp),
                        color = EduNovaSurface,
                        border = BorderStroke(1.dp, EduNovaBorder),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(
                            modifier = Modifier.padding(16.dp),
                            verticalArrangement = Arrangement.spacedBy(12.dp)
                        ) {
                            ProfileValue("Full Name", savedName)
                            HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                            ProfileValue("Email", savedEmail)
                            HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                            ProfileValue("Mobile Number", mobile.ifBlank { "Not provided" })
                            HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                            ProfileValue(
                                "Education Mode",
                                if (savedEducationMode == EducationMode.SCHOOL) "School (Class 9–12)" else "General (College & Beyond)"
                            )
                            if (savedEducationMode == EducationMode.SCHOOL) {
                                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                                ProfileValue("Education Board", board.ifBlank { "Not set" })
                                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                                ProfileValue("Class / Grade", classGrade.ifBlank { "Not set" })
                                HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                                ProfileValue("Primary Subject", subject.ifBlank { "Not set" })
                            }
                            HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                            ProfileValue("Learning interests", interests.ifBlank { "Not set" })
                            HorizontalDivider(color = EduNovaBorder.copy(alpha = 0.6f))
                            ProfileValue("Current learning level", level.ifBlank { "Beginner" })
                        }
                    }
                    Spacer(Modifier.height(2.dp))
                    Button(
                        onClick = { editing = true },
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = primaryColor)
                    ) {
                        Text("Edit Profile", fontWeight = FontWeight.SemiBold)
                    }
                    OutlinedButton(
                        onClick = onLanguage,
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, EduNovaBorder)
                    ) {
                        Text("Language", fontWeight = FontWeight.SemiBold)
                    }
            } else {
                OutlinedTextField(name, { name = it }, label = { Text("Full Name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(
                    email,
                    { email = it },
                    label = { Text("Email") },
                    isError = error != null,
                    supportingText = { error?.let { Text(it) } },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                OutlinedTextField(mobile, { mobile = it }, label = { Text("Mobile Number") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        "Education Mode",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        style = MaterialTheme.typography.labelMedium
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        EduNovaFilterChip(
                            text = "School (Class 9–12)",
                            selected = educationMode == EducationMode.SCHOOL,
                            onClick = { educationMode = EducationMode.SCHOOL }
                        )
                        EduNovaFilterChip(
                            text = "General (College & Beyond)",
                            selected = educationMode == EducationMode.GENERAL,
                            onClick = { educationMode = EducationMode.GENERAL }
                        )
                    }
                }
                if (educationMode == EducationMode.SCHOOL) {
                    OutlinedTextField(board, { board = it }, label = { Text("Education Board (e.g. CBSE, ICSE)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(classGrade, { classGrade = it }, label = { Text("Class / Grade (e.g. 10)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(subject, { subject = it }, label = { Text("Primary Subject (e.g. Science)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                }
                OutlinedTextField(interests, { interests = it }, label = { Text("Learning interests") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(level, { level = it }, label = { Text("Current learning level") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxWidth()) {
                    Button(
                        onClick = {
                            if (name.isBlank() || !email.contains("@")) {
                                error = "Enter a valid name and email."
                            } else {
                                error = null
                                viewModel.saveProfile(
                                    UserProfile(
                                        fullName = name,
                                        email = email,
                                        mobile = mobile,
                                        interests = interests,
                                        level = level,
                                        educationMode = educationMode,
                                        board = board.ifBlank { null },
                                        classGrade = classGrade.ifBlank { null },
                                        subject = subject.ifBlank { null },
                                        preferredLanguage = preferredLanguage
                                    )
                                )
                            }
                        },
                        enabled = !uiState.isSaving,
                        modifier = Modifier.weight(1f),
                        colors = ButtonDefaults.buttonColors(containerColor = primaryColor)
                    ) {
                        Text(if (uiState.isSaving) "Saving..." else "Save Changes")
                    }
                    OutlinedButton(
                        onClick = {
                            name = savedName
                            email = savedEmail
                            mobile = uiState.profile?.mobile.orEmpty()
                            interests = uiState.profile?.interests.orEmpty()
                            level = uiState.profile?.level.orEmpty()
                            educationMode = savedEducationMode
                            board = uiState.profile?.board.orEmpty()
                            classGrade = uiState.profile?.classGrade.orEmpty()
                            subject = uiState.profile?.subject.orEmpty()
                            preferredLanguage = uiState.profile?.preferredLanguage ?: "en"
                            error = null
                            editing = false
                        },
                        enabled = !uiState.isSaving,
                        modifier = Modifier.weight(1f)
                    ) { Text("Cancel") }
                }
            }
        }
    }
}
}

@Composable
private fun ProfileValue(label: String, value: String) {
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.labelMedium)
        Text(value, style = MaterialTheme.typography.bodyLarge)
    }
}
