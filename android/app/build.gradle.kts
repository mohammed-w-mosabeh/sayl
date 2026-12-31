import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

/** Set by CI from its secrets, or by scripts/build-apk.sh. Without them nothing is signed. */
fun secret(name: String) = providers.environmentVariable(name).orNull?.takeIf { it.isNotBlank() }

android {
    namespace = "io.github.mohammed_w_mosabeh.sayl.helper"
    compileSdk = 37
    buildToolsVersion = "37.0.0"

    defaultConfig {
        applicationId = "io.github.mohammed_w_mosabeh.sayl.helper"
        minSdk = 29 // Android 10: the first with TLS 1.3 of its own.
        targetSdk = 36
        versionCode = (secret("SAYL_VERSION_CODE") ?: "1").toInt()
        versionName = secret("SAYL_VERSION_NAME") ?: "0.0.0-dev"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        secret("SAYL_KEYSTORE")?.let { path ->
            create("release") {
                storeFile = file(path)
                storePassword = secret("SAYL_KEYSTORE_PASSWORD")
                keyAlias = secret("SAYL_KEY_ALIAS") ?: "sayl"
                keyPassword = secret("SAYL_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs.findByName("release")
        }
    }

    buildFeatures {
        compose = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        warningsAsErrors = true
        abortOnError = true
        // Versions move on their own schedule, not when someone builds an old commit.
        disable += listOf("GradleDependency", "NewerVersionAvailable", "AndroidGradlePluginVersion", "OldTargetApi")
    }

    dependenciesInfo {
        includeInApk = false // An encrypted blob only Google Play can read.
    }
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
        allWarningsAsErrors = true
    }
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.material3)
    implementation(libs.activity.compose)
    implementation(libs.camera.camera2)
    implementation(libs.camera.lifecycle)
    implementation(libs.camera.view)
    implementation(libs.coroutines.android)
    implementation(libs.zxing)
    constraints { implementation(libs.guava) }

    testImplementation(libs.junit)
    testImplementation(libs.json) // Android's own is only a stub on a computer.

    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test)
    androidTestImplementation(libs.androidx.test.junit)
    debugImplementation(libs.compose.ui.test.manifest)
}

tasks.withType<Test>().configureEach {
    // For InteropTest, which runs this app's client against a real sayld.
    systemProperty("sayl.pair", providers.environmentVariable("SAYL_PAIR").getOrElse(""))
    systemProperty("sayl.link", providers.environmentVariable("SAYL_LINK").getOrElse(""))
}
