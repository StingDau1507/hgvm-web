import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Khoá ký APK: nằm NGOÀI repo (~/.cache/hgvm-android/hgvm-tv-release.jks), phải giữ nguyên để cài đè/tự cập nhật được
val ksProps = Properties().apply {
    val f = file(System.getenv("HGVM_TV_KEYSTORE_PROPS") ?: "/c/hgvm-tv-keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
val serverUrl = (project.findProperty("serverUrl") as String?) ?: "http://192.168.88.243:8092"

android {
    // thư viện đường hầm (Go) ~38 MB/ABI khi không nén -> nén trong APK (Android giải nén khi cài)
    packaging { jniLibs { useLegacyPackaging = true } }
    namespace = "vn.hgvm.tv"
    compileSdk = 35
    defaultConfig {
        applicationId = "vn.hgvm.tv"
        minSdk = 26
        targetSdk = 35
        versionCode = 51
        versionName = "1.9.5"
        buildConfigField("String", "SERVER_URL", "\"$serverUrl\"")
    }
    signingConfigs {
        create("release") {
            if (ksProps.isNotEmpty()) {
                storeFile = file(ksProps["storeFile"] as String)
                storePassword = ksProps["storePassword"] as String
                keyAlias = ksProps["keyAlias"] as String
                keyPassword = ksProps["keyPassword"] as String
            }
        }
    }
    buildFeatures { buildConfig = true; compose = true }
    buildTypes {
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation(files("libs/hgvmtun.aar")) // đường hầm riêng NetBird (../tunnel, gomobile bind)
    val media3 = "1.5.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-exoplayer-hls:$media3")
    implementation("androidx.media3:media3-datasource-okhttp:$media3")
    implementation("androidx.media3:media3-ui:$media3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.tv:tv-material:1.0.0")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("io.coil-kt:coil-compose:2.7.0")
    implementation("com.google.zxing:core:3.5.3")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
}
