plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val protoUrl = (project.findProperty("protoUrl") as String?) ?: "http://192.168.88.243:8091"
val protoToken = (project.findProperty("protoToken") as String?) ?: ""

android {
    namespace = "vn.hgvm.tvproto"
    compileSdk = 35
    defaultConfig {
        applicationId = "vn.hgvm.tvproto"
        minSdk = 24
        targetSdk = 35
        versionCode = 4
        versionName = "0.4-gd0"
        buildConfigField("String", "PROTO_URL", "\"$protoUrl\"")
        buildConfigField("String", "PROTO_TOKEN", "\"$protoToken\"")
    }
    buildFeatures { buildConfig = true }
    buildTypes {
        getByName("debug") { isMinifyEnabled = false }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    val media3 = "1.5.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-exoplayer-hls:$media3")
    implementation("androidx.media3:media3-datasource-okhttp:$media3")
    implementation("androidx.media3:media3-ui:$media3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
}
