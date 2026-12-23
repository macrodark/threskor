"""Catalog of application storage modes and customer server providers.

Every user facing label and hint is externalized in English and Spanish so the command line
wizard, commands and visual monitor share one source of truth.
"""

STORAGE_MODES = ("mac", "server", "dual")

PROVIDERS = (
    "cloudflare",
    "vercel",
    "amazon_s3",
    "google_cloud_storage",
    "azure_blob",
    "backblaze_b2",
    "digitalocean_spaces",
    "wasabi",
)

# Host suffixes allowed for each provider over HTTPS. No other external host is contacted.
PROVIDER_HOST_RULES = {
    "cloudflare": (".r2.cloudflarestorage.com", "api.cloudflare.com"),
    "vercel": ("blob.vercel-storage.com", ".blob.vercel-storage.com", "api.vercel.com"),
    "amazon_s3": ("s3.amazonaws.com", ".amazonaws.com"),
    "google_cloud_storage": ("storage.googleapis.com", "oauth2.googleapis.com"),
    "azure_blob": (".blob.core.windows.net",),
    "backblaze_b2": (".backblazeb2.com",),
    "digitalocean_spaces": (".digitaloceanspaces.com",),
    "wasabi": ("s3.wasabisys.com", ".wasabisys.com"),
}

PROVIDER_SPECS = {
    "cloudflare": {
        "id": "cloudflare",
        "kind": "s3",
        "default_region": "auto",
        "fields": (
            {"key": "account_id", "secret": False, "required": True, "autofill": False, "example": "a1b2c3d4e5f6..."},
            {"key": "access_key_id", "secret": True, "required": True, "autofill": False, "example": "R2 Access Key ID"},
            {"key": "secret_access_key", "secret": True, "required": True, "autofill": False, "example": "R2 Secret Access Key"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my apps bucket"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "vercel": {
        "id": "vercel",
        "kind": "vercel_blob",
        "fields": (
            {"key": "blob_read_write_token", "secret": True, "required": True, "autofill": False, "example": "vercel_blob_rw_..."},
            {"key": "store_id", "secret": False, "required": False, "autofill": True, "example": "store_..."},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "amazon_s3": {
        "id": "amazon_s3",
        "kind": "s3",
        "default_region": "us-east-1",
        "fields": (
            {"key": "access_key_id", "secret": True, "required": True, "autofill": False, "example": "AKIA..."},
            {"key": "secret_access_key", "secret": True, "required": True, "autofill": False, "example": "Secret Access Key"},
            {"key": "region", "secret": False, "required": True, "autofill": True, "example": "us-east-1"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my apps bucket"},
            {"key": "session_token", "secret": True, "required": False, "autofill": False, "example": ""},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "google_cloud_storage": {
        "id": "google_cloud_storage",
        "kind": "gcs",
        "fields": (
            {"key": "service_account_path", "secret": False, "required": True, "autofill": False, "example": "/path/to/service_account.json"},
            {"key": "project_id", "secret": False, "required": False, "autofill": True, "example": "my gcp project"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my apps bucket"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
            {"key": "token_endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "azure_blob": {
        "id": "azure_blob",
        "kind": "azure_blob",
        "fields": (
            {"key": "account_name", "secret": False, "required": True, "autofill": False, "example": "mystorageaccount"},
            {"key": "account_key", "secret": True, "required": True, "autofill": False, "example": "Base64 Account Key"},
            {"key": "container", "secret": False, "required": True, "autofill": True, "example": "threskor"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "backblaze_b2": {
        "id": "backblaze_b2",
        "kind": "s3",
        "default_region": "us-west-004",
        "fields": (
            {"key": "access_key_id", "secret": True, "required": True, "autofill": False, "example": "Application Key ID"},
            {"key": "secret_access_key", "secret": True, "required": True, "autofill": False, "example": "Application Key"},
            {"key": "endpoint", "secret": False, "required": True, "autofill": False, "example": "https://s3.us-west-004.backblazeb2.com"},
            {"key": "region", "secret": False, "required": False, "autofill": True, "example": "us-west-004"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my apps bucket"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
        ),
    },
    "digitalocean_spaces": {
        "id": "digitalocean_spaces",
        "kind": "s3",
        "default_region": "nyc3",
        "fields": (
            {"key": "access_key_id", "secret": True, "required": True, "autofill": False, "example": "Spaces Access Key"},
            {"key": "secret_access_key", "secret": True, "required": True, "autofill": False, "example": "Spaces Secret Key"},
            {"key": "region", "secret": False, "required": True, "autofill": False, "example": "nyc3"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my space name"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
    "wasabi": {
        "id": "wasabi",
        "kind": "s3",
        "default_region": "us-east-1",
        "fields": (
            {"key": "access_key_id", "secret": True, "required": True, "autofill": False, "example": "Wasabi Access Key"},
            {"key": "secret_access_key", "secret": True, "required": True, "autofill": False, "example": "Wasabi Secret Key"},
            {"key": "region", "secret": False, "required": True, "autofill": False, "example": "us-east-1"},
            {"key": "bucket", "secret": False, "required": True, "autofill": True, "example": "my apps bucket"},
            {"key": "prefix", "secret": False, "required": False, "autofill": False, "example": "threskor/"},
            {"key": "endpoint", "secret": False, "required": False, "autofill": False, "example": ""},
        ),
    },
}

STRINGS = {
    "en": {
        "modes": {
            "mac": {
                "name": "Mac only",
                "summary": "The application lives only on this Mac. Bots handle the local inbox with zero external storage calls.",
            },
            "server": {
                "name": "Server only",
                "summary": "The application lives only on your chosen server. Threskor pulls packages when needed and leaves no permanent local copy.",
            },
            "dual": {
                "name": "Dual (Mac and Server)",
                "summary": "The application lives on this Mac as the primary copy and replicates to your server. If the server fails, local work continues and retries later.",
            },
        },
        "providers": {
            "cloudflare": {"name": "Cloudflare R2", "summary": "Object storage compatible with S3 on your Cloudflare account."},
            "vercel": {"name": "Vercel Blob", "summary": "Blob file storage on your Vercel account."},
            "amazon_s3": {"name": "Amazon S3", "summary": "Amazon Web Services S3 bucket."},
            "google_cloud_storage": {"name": "Google Cloud Storage", "summary": "Google Cloud bucket using a service account JSON file."},
            "azure_blob": {"name": "Azure Blob Storage", "summary": "Microsoft Azure storage container."},
            "backblaze_b2": {"name": "Backblaze B2", "summary": "Backblaze B2 bucket using its S3 compatible API."},
            "digitalocean_spaces": {"name": "DigitalOcean Spaces", "summary": "DigitalOcean Spaces bucket."},
            "wasabi": {"name": "Wasabi", "summary": "Wasabi cloud object storage bucket."},
        },
        "fields": {
            "account_id": {
                "label": "Account ID",
                "hint": "Find it on your Cloudflare dashboard home page or inside the R2 overview sidebar.",
            },
            "access_key_id": {
                "label": "Access Key ID",
                "hint": "Create an API key or application key in your provider dashboard. Stored locally in an owner only file.",
            },
            "secret_access_key": {
                "label": "Secret Access Key",
                "hint": "Shown once when you create the key in your provider dashboard. Stored locally in an owner only file and never displayed.",
            },
            "session_token": {
                "label": "Session token (optional)",
                "hint": "Only needed when using temporary AWS credentials.",
            },
            "bucket": {
                "label": "Bucket name",
                "hint": "Name of your storage bucket. The bot can fill this automatically from your account API once the secret is saved.",
            },
            "region": {
                "label": "Region",
                "hint": "Data center region of your bucket, such as us-east-1 or nyc3.",
            },
            "endpoint": {
                "label": "Endpoint URL",
                "hint": "For Backblaze B2, copy the S3 Endpoint shown on your bucket page. For other providers leave empty to use the official endpoint.",
            },
            "prefix": {
                "label": "Folder prefix (optional)",
                "hint": "Optional folder prefix inside the bucket to keep Threskor packages organized.",
            },
            "blob_read_write_token": {
                "label": "BLOB_READ_WRITE_TOKEN",
                "hint": "Open your Vercel Blob store, open the Tokens tab and copy the read and write token. Stored locally in an owner only file.",
            },
            "store_id": {
                "label": "Store ID (optional)",
                "hint": "Optional Vercel Blob store identifier. The bot can detect this automatically from your token.",
            },
            "service_account_path": {
                "label": "Service account JSON path",
                "hint": "Path on this Mac to the Google Cloud service account key file. Referenced in place and never copied.",
            },
            "project_id": {
                "label": "Project ID (optional)",
                "hint": "Google Cloud project identifier. The bot fills this automatically from the service account JSON file.",
            },
            "token_endpoint": {
                "label": "Token endpoint (optional)",
                "hint": "Leave empty to use the official Google OAuth2 token endpoint.",
            },
            "account_name": {
                "label": "Storage account name",
                "hint": "Name of your Azure Storage account in the Azure Portal.",
            },
            "account_key": {
                "label": "Account key",
                "hint": "Found under Security and networking, Access keys in the Azure Portal. Stored locally in an owner only file.",
            },
            "container": {
                "label": "Container name",
                "hint": "Name of the Azure Blob container. The bot can fill this automatically from your account API once the key is saved.",
            },
        },
    },
    "es": {
        "modes": {
            "mac": {
                "name": "Solo Mac",
                "summary": "La aplicación vive solo en esta Mac. Los bots usan la bandeja local sin llamadas a servidores externos.",
            },
            "server": {
                "name": "Solo servidor",
                "summary": "La aplicación vive solo en el servidor que elijas. Threskor trae paquetes cuando hace falta y no deja copia local permanente.",
            },
            "dual": {
                "name": "Dual (Mac y servidor)",
                "summary": "La aplicación vive en esta Mac como copia principal y se replica en tu servidor. Si el servidor falla, el trabajo local sigue y se reintenta luego.",
            },
        },
        "providers": {
            "cloudflare": {"name": "Cloudflare R2", "summary": "Almacenamiento de objetos compatible con S3 en tu cuenta de Cloudflare."},
            "vercel": {"name": "Vercel Blob", "summary": "Almacenamiento de archivos Blob en tu cuenta de Vercel."},
            "amazon_s3": {"name": "Amazon S3", "summary": "Bucket de Amazon Web Services S3."},
            "google_cloud_storage": {"name": "Google Cloud Storage", "summary": "Bucket de Google Cloud con archivo JSON de cuenta de servicio."},
            "azure_blob": {"name": "Azure Blob Storage", "summary": "Contenedor de almacenamiento de Microsoft Azure."},
            "backblaze_b2": {"name": "Backblaze B2", "summary": "Bucket de Backblaze B2 mediante su API compatible con S3."},
            "digitalocean_spaces": {"name": "DigitalOcean Spaces", "summary": "Bucket de DigitalOcean Spaces."},
            "wasabi": {"name": "Wasabi", "summary": "Bucket de almacenamiento en la nube de Wasabi."},
        },
        "fields": {
            "account_id": {
                "label": "Identificador de cuenta",
                "hint": "Se obtiene en el panel principal de Cloudflare o en la barra lateral de R2.",
            },
            "access_key_id": {
                "label": "Access Key ID",
                "hint": "Genera una clave de API o clave de aplicación en el panel de tu proveedor. Se guarda localmente solo para el dueño.",
            },
            "secret_access_key": {
                "label": "Secret Access Key",
                "hint": "El proveedor la muestra una sola vez al crearla. Se guarda localmente solo para el dueño y nunca se muestra.",
            },
            "session_token": {
                "label": "Token de sesión (opcional)",
                "hint": "Solo necesario cuando usas credenciales temporales de AWS.",
            },
            "bucket": {
                "label": "Nombre del bucket",
                "hint": "Nombre del bucket de almacenamiento. El bot puede llenarlo automáticamente consultando la API cuando el secreto ya está guardado.",
            },
            "region": {
                "label": "Región",
                "hint": "Región del centro de datos de tu bucket, por ejemplo us-east-1 o nyc3.",
            },
            "endpoint": {
                "label": "Dirección del endpoint",
                "hint": "En Backblaze B2 copia el S3 Endpoint que aparece en tu bucket. En otros proveedores déjalo vacío para usar el oficial.",
            },
            "prefix": {
                "label": "Prefijo de carpeta (opcional)",
                "hint": "Carpeta opcional dentro del bucket para mantener ordenados los paquetes de Threskor.",
            },
            "blob_read_write_token": {
                "label": "BLOB_READ_WRITE_TOKEN",
                "hint": "Abre tu almacén de Vercel Blob, entra a la pestaña Tokens y copia el token de lectura y escritura. Se guarda localmente solo para el dueño.",
            },
            "store_id": {
                "label": "Identificador del almacén (opcional)",
                "hint": "Identificador opcional del almacén de Vercel Blob. El bot puede detectarlo automáticamente desde tu token.",
            },
            "service_account_path": {
                "label": "Ruta del archivo JSON de cuenta de servicio",
                "hint": "Ruta en esta Mac al archivo JSON de la cuenta de servicio de Google Cloud. Solo se referencia y nunca se copia.",
            },
            "project_id": {
                "label": "Identificador del proyecto (opcional)",
                "hint": "Identificador del proyecto en Google Cloud. El bot lo llena automáticamente desde el archivo JSON.",
            },
            "token_endpoint": {
                "label": "Endpoint de token (opcional)",
                "hint": "Déjalo vacío para usar el endpoint oficial de Google OAuth2.",
            },
            "account_name": {
                "label": "Nombre de la cuenta de almacenamiento",
                "hint": "Nombre de tu cuenta de Azure Storage en el portal de Azure.",
            },
            "account_key": {
                "label": "Clave de la cuenta",
                "hint": "Disponible en Seguridad y redes, Claves de acceso en el portal de Azure. Se guarda localmente solo para el dueño.",
            },
            "container": {
                "label": "Nombre del contenedor",
                "hint": "Nombre del contenedor en Azure Blob. El bot puede llenarlo automáticamente consultando la API cuando la clave ya está guardada.",
            },
        },
    },
}


def normalize_lang(lang: str | None) -> str:
    code = (lang or "en").strip().lower()
    if code.startswith("es"):
        return "es"
    return "en"


def get_spec(provider: str) -> dict | None:
    return PROVIDER_SPECS.get((provider or "").strip().lower())


def secret_keys_for(provider: str) -> tuple:
    spec = get_spec(provider)
    if not spec:
        return ()
    return tuple(f["key"] for f in spec["fields"] if f["secret"])


def non_secret_keys_for(provider: str) -> tuple:
    spec = get_spec(provider)
    if not spec:
        return ()
    return tuple(f["key"] for f in spec["fields"] if not f["secret"])


def localized_catalog(lang: str = "en") -> dict:
    """Return a JSON ready catalog of modes, providers and localized field metadata."""
    code = normalize_lang(lang)
    pack = STRINGS[code]
    modes = []
    for m in STORAGE_MODES:
        info = pack["modes"][m]
        modes.append({"id": m, "name": info["name"], "summary": info["summary"]})
    providers = []
    for pid in PROVIDERS:
        spec = PROVIDER_SPECS[pid]
        pinfo = pack["providers"][pid]
        fields = []
        for f in spec["fields"]:
            finfo = pack["fields"][f["key"]]
            fields.append({
                "key": f["key"],
                "secret": f["secret"],
                "required": f["required"],
                "autofill": f["autofill"],
                "example": f["example"],
                "label": finfo["label"],
                "hint": finfo["hint"],
            })
        providers.append({
            "id": pid,
            "name": pinfo["name"],
            "summary": pinfo["summary"],
            "kind": spec["kind"],
            "fields": fields,
        })
    return {"language": code, "modes": modes, "providers": providers}
