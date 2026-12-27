# Agente Ollama

Un agente di intelligenza artificiale che gira interamente sul tuo computer con i modelli di [Ollama](https://ollama.com), con interfaccia nel browser su `http://localhost:5000`.

Non ha dipendenze da installare: usa solo la libreria standard di Python.

## Cosa fa

| Sezione | A cosa serve |
|---|---|
| **Chat** | Conversazione con un modello a scelta. L'agente usa strumenti (calcolatrice, data e ora, ricerca web, lettura di pagine, file) e mostra ogni passaggio. Con **Lavoro continuo** porta a termine il compito senza fermarsi a chiedere di proseguire; quando la finestra di contesto si riempie, la parte più vecchia della conversazione viene riassunta in automatico. |
| **Dot** | Agenti proattivi sempre attivi: si risvegliano da soli a intervalli o quando succede qualcosa, ricordano il lavoro tra un risveglio e l'altro e chiedono approvazione per le azioni che scegli. |
| **Swarm** | Sciami di più modelli, ciascuno con un ruolo, che collaborano a turno sullo stesso compito. Dopo il primo compito si continua a scrivere allo sciame nella stessa conversazione, che ricorda gli scambi precedenti. Per ogni membro si attiva o disattiva la modalità agentica; allo sciame si possono collegare connettori (GitHub, API HTTP) in sola lettura o con modifiche libere, usati dai membri agentici. |
| **Attività pianificate** | Richieste eseguite in automatico a un orario, a intervalli o una volta sola: dall'agente con un modello, da un dot o da uno sciame. Si creano anche dalle sezioni Dot e Swarm con il tasto **⏰ Pianifica**. |
| **Modelli online** | Collega con una chiave API Anthropic (Claude), OpenAI, Google Gemini, OpenRouter, Mistral, Groq, DeepSeek, xAI o un altro servizio con API compatibile con OpenAI, e scegli quali modelli mostrare. I modelli collegati compaiono nei menu di chat, dot, sciami e attività pianificate accanto a quelli di Ollama. |
| **Plugin** | File Python nella cartella `plugins/` che aggiungono strumenti all'agente. È incluso il plugin **github** (repository, file, issue, pull request): attivalo e inserisci il token nella sezione Plugin. |
| **Skills** | Istruzioni riutilizzabili (file Markdown in `skills/`) che l'agente carica quando servono o che richiami con `/nome`. Legge anche il formato [Agent Skills](https://agentskills.io) e installa le skill da un repository GitHub, ad esempio `obsidianmd/obsidian-skills`. |

## Requisiti

- Python 3.10 o successivo
- [Ollama](https://ollama.com/download) in esecuzione, con almeno un modello che supporti gli strumenti (non serve se usi solo modelli online), ad esempio:

```
ollama pull qwen3:4b
```

- Solo per i modelli Claude di Anthropic: il pacchetto ufficiale `anthropic`

```
python -m pip install anthropic
```

## Installazione

**Windows** (PowerShell):

```powershell
irm https://raw.githubusercontent.com/rigeneproject/agente_ollama/main/install.ps1 | iex
```

**Linux e macOS**:

```sh
curl -fsSL https://raw.githubusercontent.com/rigeneproject/agente_ollama/main/install.sh | sh
```

L'installazione scarica l'ultima release nella cartella `agente_ollama` della tua home (per cambiarla imposta la variabile `AGENTE_OLLAMA_DIR`). Rieseguire lo stesso comando aggiorna il programma senza toccare i tuoi dati.

In alternativa scarica `agente_ollama.zip` dalla pagina [Releases](https://github.com/rigeneproject/agente_ollama/releases), estrailo e avvia come indicato sotto.

## Avvio

- **Windows**: doppio clic su `avvia.bat` (o sul collegamento «Agente Ollama» creato sul Desktop).
- **Linux e macOS**: `./avvia.sh`
- **A mano, ovunque**: `python app.py` (o `python3 app.py`) e apri `http://localhost:5000`.

Per usare un'altra porta imposta la variabile `PORT`, ad esempio `PORT=5050 ./avvia.sh`. Su macOS la porta 5000 è spesso occupata da AirPlay.

Se Ollama non è sulla macchina locale o usa un'altra porta, imposta `OLLAMA_HOST`.

### Sempre acceso (Windows)

`attiva_avvio_automatico.bat` registra un'attività di Windows che avvia l'agente all'accesso e lo riavvia se si ferma. `disattiva_avvio_automatico.bat` la rimuove e ferma l'agente. Su Linux e macOS questo automatismo non è incluso: puoi avviare `guardiano.pyw` con il gestore di servizi che preferisci.

## I dot

Un dot unisce un modello a un'architettura persistente e guidata dagli eventi:

1. **Ciclo asincrono** — heartbeat a intervalli o a un orario; eventi: un tuo messaggio, file cambiati in una cartella osservata, un evento inviato da un altro programma del PC (`POST /api/dots/event`).
2. **Memoria persistente** — diario dei risvegli, registro dei compiti e un vault di note Markdown collegate tra loro con `[[Titolo]]` e divise per categoria (`Notes/`, `Categories/`, `Daily/`, sullo schema del vault di kepano). La cartella `data/dots/<id>/memory` si apre come vault in Obsidian.
3. **Strumenti** — quelli dell'agente, i plugin e strumenti propri per compiti, memoria e notifiche.
4. **Perimetro ristretto** — ogni dot lavora nella propria cartella; puoi aprirgli altre cartelle in sola lettura o in scrittura.
5. **Approvazione umana** — per ogni strumento scegli: disattivato, automatico o «chiedi conferma». Nel terzo caso l'azione resta sospesa finché non approvi, dall'interfaccia o da Telegram.
6. **Gestione del contesto** — ogni risveglio parte da uno stato compatto e il diario più vecchio viene riassunto; un modello leggero gestisce la routine e può passare la mano a un modello più grande.
7. **Canale asincrono** — messaggi nell'interfaccia e, se lo configuri, un bot Telegram per scrivergli dal telefono e ricevere notifiche e file.
8. **Connettori** — collegamenti a servizi esterni che aggiungi a mano a ciascun dot da «Modifica»: **GitHub** (token personale, repository predefinito: legge file, issue, pull request e commit; se lo consenti crea rami, scrive file con un commit, apre issue e pull request, commenta) e **API HTTP** (indirizzo di una qualunque API REST e intestazione di autenticazione). Per ogni connettore scegli: sola lettura, modifiche con la tua approvazione, modifiche libere.
9. **Attività pianificate** — con «⏰ Pianifica» affidi al dot una richiesta a un orario: viene risvegliato, la esegue con i propri strumenti e l'esito compare nella sua chat.
10. **Permessi totali** — il tasto «🔓 Permessi totali» sulla scheda del dot, dopo una conferma, gli consente di leggere e scrivere in tutto il computer (escluse le cartelle del programma), eseguire Python e usare tutti gli strumenti e i plugin attivi. Lo stesso tasto li revoca e il dot torna al suo perimetro. Gli strumenti che hai messo su «chiedi conferma» continuano a chiederla.

Con ogni dot parli in una chat: ricorda la conversazione, mostra in diretta cosa sta facendo (ragionamento, strumenti, testo che scrive), raccoglie in un'unica risposta i messaggi arrivati mentre lavorava e si può interrompere. Le richieste di approvazione compaiono nella chat con i pulsanti «Approva» e «Rifiuta»; anche il resoconto di «Sveglia ora» arriva lì. Se il server si ferma a metà risposta, il dot riprende i messaggi rimasti in sospeso al riavvio.

Limiti da conoscere:

- Il perimetro è fatto di restrizioni sulle cartelle e di approvazioni, non di un container: lo strumento «Esegui Python» non è isolato dal resto del PC. Lascialo disattivato o su «chiedi conferma».
- La memoria semantica è una ricerca per parole chiave sulle note, non un database vettoriale.
- Delle skill installate da GitHub si scaricano solo i file di testo: gli script non vengono scaricati né eseguiti, quindi le skill che si basano su programmi esterni (come `obsidian-cli`) servono solo se l'agente può usare quei programmi. Arrivano disattivate.
- I connettori disponibili sono GitHub e API HTTP generica; altri servizi si aggiungono come plugin. Non è incluso un client MCP né l'accesso a email e calendari.
- Un'attività pianificata affidata a un dot in pausa non parte e risulta come errore tra le esecuzioni.
- L'evento esterno è accettato solo da programmi sullo stesso computer.
- I dot lavorano finché il server è acceso.

## Sicurezza

- Il server accetta connessioni solo da questo computer (`127.0.0.1`).
- Gli strumenti per i file lavorano nella cartella `workspace/` e in quelle che aggiungi dalle impostazioni.
- Il tasto **Permessi elevati** della chat consente all'agente di leggere e scrivere file in tutto il computer (escluse le cartelle del programma). Chiede conferma, vale solo per la chat e si disattiva ricaricando la pagina.
- «Esegui Python» e i plugin eseguono codice sul tuo PC: sono disattivati finché non li attivi tu.
- Un dot con **permessi totali** agisce anche quando non sei presente, senza il limite delle cartelle: concedili solo ai dot di cui conosci bene la missione e revocali quando non servono più.
- I token dei connettori e del plugin GitHub sono salvati in chiaro in `data/`, solo su questo computer; l'interfaccia non li mostra più e vengono inviati soltanto al servizio a cui appartengono. Crea token con i permessi minimi necessari. Nella chat il plugin GitHub può creare issue, commenti, rami e pull request senza chiedere conferma; nei dot e negli sciami decidi tu con la modalità del connettore (negli sciami: sola lettura oppure modifiche libere, senza richiesta di approvazione).
- Le chiavi API dei modelli online sono salvate in chiaro in `data/config.json`, solo su questo computer: l'interfaccia non le mostra più dopo il salvataggio e gli strumenti per i file non possono leggere quella cartella. Con un modello online, i messaggi e i risultati degli strumenti (file letti compresi) vengono inviati al servizio scelto, che li fattura secondo il proprio listino.
- Con i modelli Claude più recenti è attivo il ripiego lato server di Anthropic: se i filtri di sicurezza rifiutano una richiesta, l'API la ripete su un altro modello Claude e la chat lo segnala.
- I tuoi dati (dot, attività, sciami, configurazione, token) stanno in `data/` e non lasciano il computer, salvo ciò che l'agente cerca sul web e i messaggi Telegram se configuri un bot.

## Struttura

```
app.py          server web e API
agent.py        ciclo dell'agente
providers.py    modelli online: Anthropic (SDK ufficiale) e API compatibili con OpenAI
tools.py        strumenti integrati e perimetro delle cartelle
dots.py         dot: sensori, memoria, approvazioni, Telegram
swarm.py        sciami di modelli
scheduler.py    attività pianificate (agente, dot, sciami)
connectors.py   connettori di dot e sciami: GitHub e API HTTP
plugins.py      caricamento dei plugin        plugins/   i tuoi plugin
skills.py       gestione delle skills         skills/    le tue skills
guardiano.pyw   tiene acceso il server
static/         interfaccia web
```

Provato su Windows 11 con Python 3.14. Gli script per Linux e macOS non sono stati ancora provati su quei sistemi: segnala eventuali problemi nelle Issues.

## Licenza

MIT: vedi il file [LICENSE](LICENSE).
