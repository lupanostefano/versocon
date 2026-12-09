# VersoCon 0.3.11 — security and download verification

VersoCon processes documents, images and media locally. The interface connects to a service bound to `127.0.0.1`. Checking for updates requires a connection. See the [privacy information](privacy.md) for what each distribution channel accesses.

Download the Windows x64 installer from the [official release](https://github.com/lupanostefano/versocon/releases/tag/v0.3.11) or install VersoCon from [Microsoft Store](https://apps.microsoft.com/detail/9ngcr80nk3kc). The Store distributes its own signed package and manages Store updates.

**GitHub installer SHA-256** `08aa12dd8967bb1ad7c337e553eabf2fd311bbfa462884017b5a5d3262a6536d`

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath .\versocon-setup-0.3.11.exe
```

Compare the result with the digest above before running the installer. To report a security issue privately, use [GitHub private vulnerability reporting](https://github.com/lupanostefano/versocon/security/advisories/new) if available, or consult the repository’s [Security tab](https://github.com/lupanostefano/versocon/security) for reporting instructions.

## Italiano

VersoCon elabora documenti, immagini e contenuti multimediali sul PC. L’interfaccia comunica con un servizio locale su `127.0.0.1`. Il controllo degli aggiornamenti richiede una connessione. L’[informativa sulla privacy](privacy.md) descrive il comportamento dei diversi canali.

Scarica l’installer Windows x64 dalla [release ufficiale](https://github.com/lupanostefano/versocon/releases/tag/v0.3.11) oppure installa VersoCon da [Microsoft Store](https://apps.microsoft.com/detail/9ngcr80nk3kc). Lo Store distribuisce il proprio pacchetto firmato e gestisce gli aggiornamenti di quell’edizione.

Confronta l’hash restituito dal comando con il valore SHA-256 riportato sopra prima di eseguire l’installer GitHub. Per segnalare in privato un problema di sicurezza, usa la [segnalazione privata su GitHub](https://github.com/lupanostefano/versocon/security/advisories/new) se disponibile, oppure consulta la scheda [Security](https://github.com/lupanostefano/versocon/security) del repository.
