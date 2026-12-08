plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

/** URL base desde una propiedad de Gradle; debe ser https:// y terminar en "/" (Secure Channel). */
fun httpsBaseUrl(property: String, default: String): String {
    val url = (project.findProperty(property) as String?)?.trim()?.takeIf { it.isNotEmpty() } ?: default
    require(url.startsWith("https://") && url.endsWith("/")) {
        "$property debe empezar por https:// y terminar en / (recibido: $url)"
    }
    return url
}

android {
    namespace = "com.insightfulgames.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.insightfulgames.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0.0"
    }

    buildTypes {
        debug {
            // Secure Channel (docs/secure-channel-tls.md): la app habla HTTPS con reverse-proxy-mobile.
            // 10.0.2.2 = el localhost del PC visto desde el emulador; 8444 = MOBILE_HTTPS_PORT.
            // El certificado de desarrollo debe incluir 10.0.2.2. Su CA (../certs/ca-desarrollo.crt, la copian
            // iniciar.cmd e iniciar.sh) se empaqueta sola en esta variante: ver configurarRedDebug más abajo.
            // En un dispositivo físico: -PinsightfulDebugBaseUrl=https://<IP-o-nombre-del-PC>:8444/
            // La URL debe terminar en "/" y no lleva el prefijo /api.
            buildConfigField("String", "BASE_URL", "\"${httpsBaseUrl("insightfulDebugBaseUrl", "https://10.0.2.2:8444/")}\"")
        }
        release {
            isMinifyEnabled = false
            // Producción: dominio real con certificado de una CA pública (el release solo confía en las del sistema).
            // -PinsightfulReleaseBaseUrl=https://api.tu-dominio.com/  (o en gradle.properties)
            buildConfigField("String", "BASE_URL", "\"${httpsBaseUrl("insightfulReleaseBaseUrl", "https://CAMBIAR-POR-TU-DOMINIO/")}\"")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}


/**
 * Configuración de red de la variante debug (Secure Channel). Copia src/debug/network_security_config.plantilla.xml
 * a los recursos generados de debug (build/generated/res/configurarRedDebug). Si existe ../certs/ca-desarrollo.crt
 * (la CA de mkcert del PC, solo el certificado público), la empaqueta como @raw/ca_desarrollo y la agrega a las CA
 * de confianza. Sin ese archivo, la app debug confía solo en las CA del sistema y en las instaladas a mano en el
 * dispositivo, y el build lo avisa.
 * La variante release no cambia: usa src/main/res/xml/network_security_config.xml (solo CA del sistema).
 */
abstract class ConfigurarRedDebug : DefaultTask() {
    @get:InputFile
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val plantilla: RegularFileProperty

    @get:InputFiles
    @get:PathSensitive(PathSensitivity.NONE)
    abstract val caDesarrollo: ConfigurableFileCollection

    @get:OutputDirectory
    abstract val salida: DirectoryProperty

    @TaskAction
    fun generar() {
        val res = salida.get().asFile
        res.deleteRecursively()
        var xml = plantilla.get().asFile.readText()
        val ca = caDesarrollo.files.firstOrNull { it.isFile }
        if (ca != null) {
            ca.copyTo(File(res, "raw/ca_desarrollo.pem"), overwrite = true)
            xml = xml.replace("<!-- CA_DESARROLLO -->", "<certificates src=\"@raw/ca_desarrollo\" />")
        } else {
            logger.warn(
                "Sin certs/ca-desarrollo.crt: la app debug solo confiará en las CA instaladas en el dispositivo. " +
                    "Ejecuta iniciar.cmd (Windows) o bash iniciar.sh (macOS/Linux) en la raíz del repositorio.",
            )
        }
        File(res, "xml").mkdirs()
        File(res, "xml/network_security_config.xml").writeText(xml)
    }
}

val configurarRedDebug = tasks.register<ConfigurarRedDebug>("configurarRedDebug") {
    plantilla.set(layout.projectDirectory.file("src/debug/network_security_config.plantilla.xml"))
    caDesarrollo.from(rootProject.projectDir.resolve("../certs/ca-desarrollo.crt").normalize())
    // salida la fija AGP (build/generated/res/configurarRedDebug) al registrarla abajo
}

androidComponents {
    onVariants(selector().withBuildType("debug")) { variant ->
        variant.sources.res?.addGeneratedSourceDirectory(configurarRedDebug, ConfigurarRedDebug::salida)
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.09.00")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    debugImplementation("androidx.compose.ui:ui-tooling")

    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-compose:1.9.2")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.6")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.6")
    implementation("androidx.navigation:navigation-compose:2.8.2")
    // Contrato (sección 16): el token se guarda cifrado con Android Keystore.
    implementation("androidx.security:security-crypto:1.1.0-alpha06")

    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")

    implementation("com.squareup.retrofit2:retrofit:2.11.0")
    implementation("com.squareup.retrofit2:converter-kotlinx-serialization:2.11.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.squareup.okhttp3:logging-interceptor:4.12.0")

    testImplementation("junit:junit:4.13.2")
}
