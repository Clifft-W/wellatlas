/**
 * Everything in English. Regulators publish in their own language (Portuguese in Brazil, Spanish in
 * Argentina, Mexico and Colombia; OpenStreetMap names in Arabic, Russian, Chinese...), so:
 *   - field names and the common status / type values are translated here, instantly, by dictionary
 *   - anything else (names, fields, free text) is translated by /api/translate (Workers AI, cached),
 *     shown with the original next to it
 *   - text in another script (Arabic, Cyrillic, Chinese...) also gets a pronounceable Latin spelling
 */
import anyAscii from "any-ascii";
import { API_BASE } from "./data";
import { esc } from "./util";

// ------------------------------------------------------------ languages
const AR = "arabic", ES = "spanish", PT = "portuguese", FR = "french", RU = "russian";
const REGION_LANG: Record<string, string> = {
  BR: PT, AO: PT, MZ: PT, PT: PT,
  AR: ES, MX: ES, CO: ES, PE: ES, VE: ES, EC: ES, BO: ES, CL: ES, CU: ES, GT: ES, ES: ES, GQ: ES,
  FR: FR, CI: FR, SN: FR, GA: FR, CG: FR, CD: FR, CM: FR, TD: FR, NE: FR, TN: FR, MA: FR, DZ: AR,
  IT: "italian", DE: "german", AT: "german", PL: "polish", RO: "romanian", HR: "croatian", HU: "hungarian",
  CZ: "czech", SK: "slovak", BG: "bulgarian", RS: "serbian", AL: "albanian", LT: "lithuanian", LV: "latvian",
  GR: "greek", CY: "greek", TR: "turkish", RU: RU, BY: RU, KZ: RU, TM: RU, UA: "ukrainian", AZ: "azerbaijani",
  UZ: "uzbek", GE: "georgian", MN: "mongolian",
  SA: AR, IQ: AR, KW: AR, AE: AR, QA: AR, OM: AR, YE: AR, SY: AR, BH: AR, LY: AR, EG: AR, SD: AR, MR: AR,
  IR: "persian", AF: "persian", PK: "urdu", BD: "bengali", MM: "burmese", TH: "thai", VN: "vietnamese",
  ID: "indonesian", MY: "malay", BN: "malay", CN: "chinese", TW: "chinese", JP: "japanese",
};
const regionCode = (region: string) => (region || "").split(/[-:]/)[0].toUpperCase();
const nonLatin = (s: string) => /[^\u0000-\u024F\u1E00-\u1EFF\u2000-\u206F\u20A0-\u20CF\u2100-\u214F°±²³µ·×÷]/.test(s);

/** The language a string is probably in, or null when it's English (or a code). */
export function langOf(text: string, region: string): string | null {
  const r = regionCode(region);
  if (/[\u0600-\u06FF]/.test(text)) return r === "IR" || r === "AF" ? "persian" : r === "PK" ? "urdu" : AR;
  if (/[\u0400-\u04FF]/.test(text)) return ({ UA: "ukrainian", BG: "bulgarian", RS: "serbian", MN: "mongolian" } as Record<string, string>)[r] || RU;
  if (/[\u3040-\u30FF]/.test(text)) return "japanese";
  if (/[\u4E00-\u9FFF]/.test(text)) return r === "JP" ? "japanese" : "chinese";
  if (/[\uAC00-\uD7AF]/.test(text)) return "korean";
  if (/[\u0E00-\u0E7F]/.test(text)) return "thai";
  if (/[\u0370-\u03FF]/.test(text)) return "greek";
  if (/[\u10A0-\u10FF]/.test(text)) return "georgian";
  if (/[\u0590-\u05FF]/.test(text)) return "hebrew";
  if (/[\u0900-\u097F]/.test(text)) return "hindi";
  if (/[\u0980-\u09FF]/.test(text)) return "bengali";
  if (/[\u1000-\u109F]/.test(text)) return "burmese";
  return REGION_LANG[r] || null;
}

// ------------------------------------------------------------ dictionaries
/** Fold case, accents and broken encodings (e.g. "InjeÃ§Ã£o", "Inje¿¿o") to one lookup key. */
function fixMojibake(s: string) {
  if (!/[ÃÂ]/.test(s)) return s;
  try { return decodeURIComponent(escape(s)); } catch { return s; }
}
const fold = (s: string) => fixMojibake(s).normalize("NFD").replace(/[\u0300-\u036f]/g, "").toUpperCase()
  .replace(/[^A-Z0-9/&+]+/g, " ").trim();

// Values: Portuguese (Brazil, ANP) and Spanish (Argentina SEN, Mexico CNIH, Colombia ANH)
const V: Record<string, string> = {
  // --- Brazil: situação (status)
  "FECHADO": "Shut in", "ABANDONADO PERMANENTEMENTE": "Permanently abandoned", "PRODUZINDO": "Producing",
  "ABANDONADO TEMPORARIAMENTE COM MONITORAMENTO": "Temporarily abandoned, monitored",
  "ABANDONADO TEMPORARIAMENTE SEM MONITORAMENTO": "Temporarily abandoned, not monitored",
  "ARRASADO": "Plugged and site cleared", "INJETANDO": "Injecting", "DEVOLVIDO": "Returned to the government",
  "ABANDONADO AGUARDANDO ABANDONO DEFINITIVO/ARRASAMENTO": "Abandoned, awaiting permanent plugging / site clearance",
  "CEDIDO PARA A CAPTACAO DE AGUA": "Handed over as a water well", "ABANDONADO POR LOGISTICA EXPLORATORIA": "Abandoned for exploration logistics",
  "EM INTERVENCAO": "Workover in progress", "OPERANDO PARA DESCARTE": "Operating as a disposal well",
  "EQUIPADO AGUARDANDO INICIO DE OPERACAO": "Equipped, awaiting start of operation", "OPERANDO PARA CAPTACAO DE AGUA": "Operating as a water supply well",
  "ABANDONADO/PARADO AGUARDANDO INTERVENCAO PARA AVALIACAO COMPLETACAO OU RESTAURACAO": "Abandoned / idle, awaiting workover for evaluation, completion or restoration",
  "OUTRO": "Other", "EM PERFURACAO": "Drilling", "EM COMPLETACAO": "Being completed", "EM AVALIACAO": "Under evaluation",
  "PRODUZINDO E INJETANDO": "Producing and injecting", "EM OBSERVACAO": "Under observation", "EQUIPADO AGUARDANDO INICIO DE PRODUCAO": "Equipped, awaiting start of production",
  // Brazil: categoria / tipo
  "DESENVOLVIMENTO": "Development", "PIONEIRO": "Wildcat (exploration)", "EXTENSAO": "Extension (appraisal)", "ESPECIAL": "Special",
  "INJECAO": "Injection", "PIONEIRO ADJACENTE": "Adjacent wildcat", "ESTRATIGRAFICO": "Stratigraphic", "JAZIDA MAIS PROFUNDA": "Deeper pool test",
  "JAZIDA MAIS RASA": "Shallower pool test", "ESTOCAGEM": "Storage", "EXPLOTATORIO": "Production (exploitation)", "EXPLORATORIO": "Exploration",
  "PUBLICO": "Public", "CONFIDENCIAL": "Confidential", "DEFINITIVA": "Final", "PROVISORIA": "Provisional",
  "DIRECIONAL": "Directional", "EXISTE": "Available", "T": "Onshore (land)", "M": "Offshore (sea)", "S": "Yes", "N": "No",
  // Brazil: reclassificação (result)
  "PRODUTOR COMERCIAL DE PETROLEO": "Commercial oil producer", "SECO SEM INDICIOS": "Dry, no shows", "INJECAO DE AGUA": "Water injection",
  "ABANDONADO POR OUTRAS RAZOES": "Abandoned for other reasons", "ABANDONADO POR ACIDENTE MECANICO": "Abandoned after a mechanical failure",
  "SECO COM INDICIOS DE PETROLEO": "Dry with oil shows", "OBSERVACAO": "Observation", "PRODUTOR SUBCOMERCIAL DE PETROLEO": "Subcommercial oil producer",
  "EXTENSAO PARA PETROLEO": "Oil extension (appraisal)", "PORTADOR DE PETROLEO": "Oil bearing", "INDEFINIDO": "Undefined",
  "PRODUTOR COMERCIAL DE PETROLEO E GAS NATURAL": "Commercial oil and gas producer", "PRODUTOR COMERCIAL DE GAS NATURAL": "Commercial gas producer",
  "DESCOBRIDOR DE CAMPO COM PETROLEO": "Oil field discovery", "DESCOBRIDOR DE NOVA JAZIDA PETROLEO": "New oil pool discovery",
  "SECO COM INDICIOS GAS NATURAL": "Dry with gas shows", "PRODUTOR SUBCOMERCIAL DE GAS NATURAL": "Subcommercial gas producer",
  "SECO COM INDICIOS DE PETROLEO E GAS NATURAL": "Dry with oil and gas shows", "PORTADOR DE GAS NATURAL": "Gas bearing", "INJECAO DE VAPOR": "Steam injection",
  "OUTRAS FINALIDADES": "Other purposes", "PRODUTOR COMERCIAL DE PETROLEO GAS NATURAL E CONDENSADO": "Commercial oil, gas and condensate producer",
  "DESCOBRIDOR DE CAMPO COM GAS NATURAL": "Gas field discovery", "ABANDONADO POR OBJETIVO/ALVO NAO ATINGIDO": "Abandoned, target not reached",
  "EXTENSAO PARA GAS NATURAL": "Gas extension (appraisal)", "PORTADOR DE PETROLEO E GAS NATURAL": "Oil and gas bearing",
  "EXTENSAO PARA PETROLEO E GAS NATURAL": "Oil and gas extension (appraisal)", "DESCOBRIDOR DE NOVA JAZIDA GAS NATURAL": "New gas pool discovery",
  "INJECAO DE GAS NATURAL": "Gas injection", "PRODUTOR SUBCOMERCIAL DE PETROLEO E GAS NATURAL": "Subcommercial oil and gas producer",
  "PRODUTOR COMERCIAL DE GAS NATURAL E CONDENSADO": "Commercial gas and condensate producer", "ABANDONADO POR OBJETIVO FORA DE PREVISAO": "Abandoned, target not where predicted",
  "DESCOBRIDOR DE CAMPO COM PETROLEO E GAS NATURAL": "Oil and gas field discovery", "DESCOBRIDOR DE NOVA JAZIDA PETROLEO E GAS NATURAL": "New oil and gas pool discovery",
  "PRODUCAO DE AGUA": "Water production", "EXTENSAO PARA PETROLEO GAS NATURAL E CONDENSADO": "Oil, gas and condensate extension (appraisal)",
  "PRODUTOR SUBCOMERCIAL DE GAS NATURAL E CONDENSADO": "Subcommercial gas and condensate producer", "ABANDONADO POR PERDA CIRCULACAO": "Abandoned after lost circulation",
  "EXTENSAO PARA GAS NATURAL E CONDENSADO": "Gas and condensate extension (appraisal)", "DESCOBRIDOR DE CAMPO COM GAS NATURAL E CONDENSADO": "Gas and condensate field discovery",
  "ABANDONADO POR IMPOSSIBILIDADE DE AVALIACAO": "Abandoned, could not be evaluated", "DESCOBRIDOR DE NOVA JAZIDA GAS NATURAL E CONDENSADO": "New gas and condensate pool discovery",
  "SECO COM INDICIOS DE GAS NATURAL E CONDENSADO": "Dry with gas and condensate shows", "PORTADOR DE GAS NATURAL E CONDENSADO": "Gas and condensate bearing",
  "DESCOBRIDOR DE CAMPO COM PETROLEO GAS NATURAL E CONDENSADO": "Oil, gas and condensate field discovery", "PORTADOR DE PETROLEO GAS NATURAL E CONDENSADO": "Oil, gas and condensate bearing",
  "DESCARTE DE AGUA": "Water disposal", "INJECAO DE AGUA ADITIVADA": "Treated water injection",
  "DESCOBRIDOR DE NOVA JAZIDA PETROLEO GAS NATURAL E CONDENSADO": "New oil, gas and condensate pool discovery", "EXPERIMENTAL": "Experimental",
  "INJECAO DE QUALQUER OUTRO FLUIDO": "Injection of another fluid", "PESQUISA MINERAL": "Mineral exploration", "ABANDONADO POR ERUPCAO": "Abandoned after a blowout",
  "PRODUTOR SUBCOMERCIAL DE PETROLEO GAS NATURAL E CONDENSADO": "Subcommercial oil, gas and condensate producer", "TREINAMENTO": "Training",
  "CONTROLE DE ERUPCAO": "Blowout control (relief)", "INJECAO DE CO2": "CO2 injection",
  // --- Argentina: tipo de estado / pozo / extracción
  "EXTRACCION EFECTIVA": "Producing", "ABANDONADO": "Abandoned", "EN ESTUDIO": "Under study", "EN RESERVA PARA RECUP SEC /ASIST": "Reserved for secondary / enhanced recovery",
  "EN INYECCION EFECTIVA": "Injecting", "PARADO TRANSITORIAMENTE": "Temporarily shut in", "A ABANDONAR": "To be abandoned",
  "EN ESPERA DE REPARACION": "Awaiting repair", "OTRAS SITUACION INACTIVO": "Other, inactive", "ABANDONO TEMPORARIO": "Temporarily abandoned",
  "PARADO ALTA RELACION AGUA/PETROLEO": "Shut in, high water/oil ratio", "EN RESERVA DE GAS": "Gas well on reserve", "OTRAS SITUACION ACTIVO": "Other, active",
  "PARADO ALTA RELACION GAS/PETROLEO": "Shut in, high gas/oil ratio", "NO INFORMADO": "Not reported", "MANTENIMIENTO DE PRESION": "Pressure maintenance",
  "EN REPARACION": "Under repair", "PETROLIFERO": "Oil well", "OTRO TIPO": "Other type", "INYECCION DE AGUA": "Water injection", "GASIFERO": "Gas well",
  "SUMIDERO": "Disposal (sink) well", "ACUIFERO": "Water well", "INYECCION DE GAS": "Gas injection", "MONITOREO DE ALMACENAMIENTO": "Storage monitoring",
  "BIDIRECCIONAL DE ALMACENAMIENTO": "Gas storage (injection and withdrawal)", "EXPLOTACION": "Production (exploitation)", "EXPLORACION": "Exploration",
  "SERVICIO": "Service", "ALMACENAMIENTO": "Storage", "DESARROLLO": "Development", "AVANZADA": "Step-out (appraisal)", "INYECTOR DE AGUA": "Water injector",
  "EXTENSION": "Extension (appraisal)", "EXPLORATORIO PROFUNDO": "Deep exploration", "INYECTOR TERCIARIA": "Tertiary (EOR) injector", "ESTUDIO": "Study",
  "CONTROL": "Monitoring", "PRODUCTOR DE AGUA": "Water producer", "ALMACENAMIENTO DE GAS": "Gas storage", "EXPLORATORIO SOMERO": "Shallow exploration",
  "INYECTOR DE GAS": "Gas injector", "INYECTOR DE VAPOR": "Steam injector", "CONVENCIONAL": "Conventional", "NO CONVENCIONAL": "Unconventional",
  "SIN RESERVORIO": "No reservoir", "NO DISCRIMINADO": "Not broken out", "SHALE": "Shale", "TIGHT": "Tight", "SI": "Yes", "NO": "No",
  "SIN SISTEMA DE EXTRACCION": "No lift system", "BOMBEO MECANICO": "Beam pump (rod lift)", "SURGENCIA NATURAL": "Natural flow", "ELECTROSUMERGIBLE": "Electric submersible pump (ESP)",
  "CAVIDAD PROGRESIVA": "Progressive cavity pump", "PISTONEO SWABBING": "Swabbing", "PLUNGER LIFT": "Plunger lift", "GAS LIFT": "Gas lift",
  "OTROS TIPOS DE EXTRACCION": "Other lift method", "BOMBEO HIDRAULICO": "Hydraulic pump", "JET PUMP": "Jet pump",
  "GOLFO SAN JORGE": "San Jorge Gulf", "NEUQUINA": "Neuquén", "NOROESTE": "Northwest", "NORESTE": "Northeast", "ESTADO NACIONAL": "Federal (national waters)",
  "FORMACION IMPRODUCTIVA": "Non-productive formation", "BASAMENTO": "Basement",
  // --- Mexico: estado actual / clasificación / hidrocarburo / ubicación
  "INACTIVO": "Inactive", "CERRADO": "Shut in", "PRODUCTOR": "Producer", "TAPONAMIENTO PERMANENTE": "Permanently plugged", "TAPONAMIENTO TEMPORAL": "Temporarily plugged",
  "INYECTOR PARA RECUPERACION SECUNDARIA O MEJORADA": "Injector for secondary or enhanced recovery", "CERRADO ESPERANDO INSTALACIONES DE PRODUCCION": "Shut in, awaiting production facilities",
  "OPERANDO": "Operating", "SUSPENDIDO": "Suspended", "INYECTOR RECUPERACION SECUNDARIA O MEJORADA": "Injector for secondary or enhanced recovery",
  "INYECTOR PARA DISPOSICION O DISPOSICION O CONVERTIDO EN DE DISPOSICION DE RESIDUOS O RECORTES": "Disposal injector (waste or cuttings), or converted to disposal",
  "PRODUCTOR CON INSTALACIONES TEMPORALES": "Producing through temporary facilities", "ESPERANDO ABANDONO": "Awaiting abandonment", "EN CONSTRUCCION": "Being drilled / built",
  "CANCELADO": "Cancelled", "ABANDONO PERMANENTE": "Permanently abandoned", "DE DESARROLLO": "Development", "EXPLORATORIO EN NUEVO CAMPO": "Exploration, new field",
  "DELIMITADOR": "Delineation (appraisal)", "EXPLORATORIO EN NUEVO YACIMIENTO": "Exploration, new pool", "INYECTOR": "Injector",
  "DE SONDEO ESTRATIGRAFICO": "Stratigraphic test", "ALIVIO": "Relief well", "POZO DE AGUA": "Water well", "EVALUADOR YACIMIENTO MAS PROFUNDO": "Deeper pool evaluation",
  "DE EVALUACION": "Appraisal", "VERTICAL": "Vertical", "DIRECCIONAL": "Directional", "HORIZONTAL": "Horizontal", "DIRECCIONAL J": "Directional (J-shape)",
  "DESVIADO": "Deviated", "DIRECCIONAL S": "Directional (S-shape)", "MULTILATERAL": "Multilateral", "EN PERFORACION": "Drilling",
  "ACEITE": "Oil", "ACEITE GAS": "Oil and gas", "GAS": "Gas", "GAS CONDENSADO": "Gas condensate", "CONDENSADO": "Condensate", "GAS SECO": "Dry gas",
  "ACEITE SUPERLIGERO": "Extra-light oil", "GAS HUMEDO": "Wet gas", "ACEITE Y GAS": "Oil and gas", "GAS Y CONDENSADO": "Gas and condensate",
  "ACEITE LIGERO": "Light oil", "ACEITE NEGRO": "Black oil", "ACEITE MEDIO": "Medium oil", "ACEITE PESADO": "Heavy oil", "ACEITE EXTRAPESADO": "Extra-heavy oil",
  "ACEITE PESADO GAS Y CONDENSADO": "Heavy oil, gas and condensate", "ACEITE SUPERLIGERO Y GAS NATURAL ASOCIADO": "Extra-light oil and associated gas",
  "ACEITE INTERMEDIO": "Intermediate oil", "TERRESTRE": "Onshore", "AGUAS SOMERAS": "Shallow water", "AGUAS PROFUNDAS": "Deep water",
  "AGUAS ULTRAPROFUNDAS": "Ultra-deep water", "AGUAS ULTRA PROFUNDAS": "Ultra-deep water", "AGUAS TERRITORIALES": "Territorial waters",
  "DISPONIBLE": "Available", "NO DISPONIBLE": "Not available", "NO DISPONIBLE SIN DOCUMENTOS": "Not available, no documents",
  "ZONA TAMPICO MISANTLA": "Tampico-Misantla area", "ZONA CUENCA DEL SURESTE": "Southeast Basin area", "ZONA BURGOS": "Burgos area",
  "ZONA AGUAS SOMERAS": "Shallow-water area", "ZONA VERACRUZ": "Veracruz area", "ZONA AGUAS PROFUNDAS": "Deep-water area",
  // --- Colombia
  "VALLE MEDIO DEL MAGDALENA": "Middle Magdalena Valley", "LLANOS ORIENTALES": "Eastern Llanos", "VALLE SUPERIOR DEL MAGDALENA": "Upper Magdalena Valley",
  "VALLE INFERIOR DEL MAGDALENA": "Lower Magdalena Valley", "CORDILLERA ORIENTAL": "Eastern Cordillera", "EXTRANJERO": "Abroad", "AREA NO PROSPECTIVA": "Non-prospective area",
};
const VALUES = new Map(Object.entries(V).map(([k, v]) => [fold(k), v]));

// Field (column) names, by region
const L: Record<string, Record<string, string>> = {
  BR: { POCO: "Well name (ANP)", CADASTRO: "ANP registry number", OPERADOR: "Operator", POCO_OPERA: "Operator's well name", ESTADO: "State", BACIA: "Basin",
    BLOCO: "Block", SIG_CAMPO: "Field code", CAMPO: "Field", TERRA_MAR: "Land or sea", POS_ANP: "Drilled after ANP was created (1998)", TIPO: "Type",
    CATEGORIA: "Category", RECLASSIFI: "Result (reclassification)", SITUACAO: "Status", INICIO: "Spud date", TERMINO: "Drilling end date", CONCLUSAO: "Completion date",
    TITULARIDA: "Data ownership", DATUM_HORI: "Horizontal datum", TIPO_COORD: "Coordinate type", DIRECAO: "Trajectory", PROF_VERT: "True vertical depth (m)",
    PROF_SOND: "Driller's depth (m)", PROF_MEDID: "Measured depth (m)", REF_PROFUN: "Depth reference", MESA_ROTAT: "Rotary table height (m)",
    COTA_ALTIM: "Ground elevation (m)", LAMINA_DAG: "Water depth (m)", DATUM_VERT: "Vertical datum", P_CONVEN: "Conventional logs", P_ESPEC: "Special logs",
    SIG_SONDA: "Rig code", NOME_SONDA: "Rig name", CDPE: "Exploration data package (CDPE)", P_DIGITAIS: "Digital logs", GEO_GRUP_F: "Group at total depth",
    GEO_FORM_F: "Formation at total depth", GEO_MEMB_F: "Member at total depth", DADOS_DIRE: "Directional survey", AT_PRESAL: "Reached the pre-salt",
    AGP: "Geological well report (AGP)", GEOQUIMICA: "Geochemistry", TESTE_CABO: "Wireline formation test", PC: "Pressure / core data", CANHONEIO: "Perforation record",
    PAG: "Final well report (PAG)", TESTE_FORM: "Formation test (DST)", SISMICA: "Seismic", TEMPO_PROF: "Time-depth (checkshot) data", P_PROCESS: "Processed logs",
    TESTEMUNHO: "Cores", DUR_PERFUR: "Drilling duration record", A_LATERAL: "Sidewall cores", OGR_FID: "Row number in source file" },
  AR: { IDENTIFICA: "SEN well ID", SIGLA: "Well code", EMPRESA: "Company", AREA: "Concession area", YACIMIENTO: "Field", FORMACION: "Formation", CUENCA: "Basin",
    PROVINCIA: "Province", DEPARTAMENTO: "Department (county)", COTA: "Elevation", PROFUNDIDA: "Depth", CLASIFICAC: "Classification", SUBCLASIFI: "Sub-classification",
    TIPO_RECUR: "Resource type", SUB_TIPO_R: "Resource sub-type", GASPLUS: "Gas Plus programme", TIPO_POZO: "Well type", TIPO_EXTRA: "Lift method",
    TIPO_ESTAD: "Status", FECHA_INIC: "Drilling start date", FECHA_FIN_: "Drilling end date", FECHA_DATA: "Data date", FECHA_BAJA: "Retirement date",
    COORDENADA: "Coordinates", GlobalID: "Record ID (ArcGIS)" },
  MX: { pozo: "Well", campo: "Field", entidad: "State", ubicacin: "Location (onshore / water depth)", clasificac: "Classification", tipo_de_hi: "Hydrocarbon type",
    estado_act: "Current status", fecha_inic: "Drilling start date", fecha_fin_: "Drilling end date", profundida: "Measured depth (m)", profundi_1: "True vertical depth (m)",
    trayectori: "Trajectory", disponible: "Documents available", pozos: "Region (activity zone)", objectid: "Record number" },
  CO: { UWI: "Unique well identifier", WELL_NAME: "Well name", GEOLOGIC_P: "Geological basin", DATUM: "Coordinate datum", VISIBLE: "Publicly visible",
    URL_CONSULTA: "Look-up page" },
};

/** English name of a published column: dictionary first, then a cleaned-up version of the code. */
export function labelEn(col: string, region: string, given?: string): string {
  const d = L[regionCode(region)];
  if (d) {
    const hit = d[col] ?? Object.entries(d).find(([k]) => k.toLowerCase() === col.toLowerCase())?.[1];
    if (hit) return hit;
  }
  if (given && given !== col) return given;
  // wlbDrillingOperator -> Drilling operator; BOREHOLE_TYPE_CODE -> Borehole type code
  let s = col.replace(/^(wlb|fld|dsc|cmp|prf|lic)(?=[A-Z])/, "").replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_]+/g, " ").trim();
  if (s === s.toUpperCase()) s = s.toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

// ------------------------------------------------------------ rendering
const looksLikeWords = (s: string) => /\p{L}{4,}/u.test(s) && !/^https?:\/\//.test(s) && !/^[\d\s.,:/-]+$/.test(s);
const roman = (s: string) => (nonLatin(s) ? anyAscii(s).replace(/\s+/g, " ").trim() : "");

/**
 * HTML for a value in English. Dictionary hits are instant; other foreign text is shown as-is and
 * marked for fillTranslations(). kind "name": always keep the original visible (it's what the
 * regulator and locals call it); "operator": company names aren't translated, only romanized.
 */
export function tv(value: unknown, region: string, kind: "value" | "name" | "operator" = "value"): string {
  if (value === null || value === undefined) return "";
  const s = String(value).trim();
  if (!s) return "";
  const lang = langOf(s, region);
  const rom = roman(s);
  if (!lang && !rom) return esc(s);
  const hit = kind !== "operator" ? VALUES.get(fold(s)) : undefined;
  const romHtml = rom ? `<span class="tr-say" title="Pronunciation (romanized)">say “${esc(rom)}”</span>` : "";
  if (hit) return `${esc(hit)} <span class="tr-orig" title="As published">${esc(s)}</span>${romHtml}`;
  if (kind === "operator" || !lang || !looksLikeWords(s)) return `${esc(s)}${romHtml}`;
  return `<span class="tr-pending" data-tr="${esc(lang)}" data-o="${esc(s)}">${esc(s)}</span>${romHtml}`;
}

/** Plain-text English for places where HTML can't go (titles, hover cards): dictionary only. */
export function tvText(value: unknown, region: string): string {
  const s = String(value ?? "").trim();
  if (!s) return "";
  const hit = VALUES.get(fold(s));
  const rom = roman(s);
  return hit || (rom && rom !== s ? `${s} (${rom})` : s);
}

/** Translate every marked string inside root, in batches per language. Originals stay alongside. */
export async function fillTranslations(root: HTMLElement) {
  const els = [...root.querySelectorAll<HTMLElement>("[data-tr]")];
  const byLang = new Map<string, HTMLElement[]>();
  for (const el of els) byLang.set(el.dataset.tr!, [...(byLang.get(el.dataset.tr!) || []), el]);
  for (const [lang, list] of byLang) {
    const uniq = [...new Set(list.map((e) => e.dataset.o!))];
    for (let i = 0; i < uniq.length; i += 40) {
      const chunk = uniq.slice(i, i + 40);
      const r = await fetch(`${API_BASE}/translate`, { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ from: lang, texts: chunk }) }).then((x) => (x.ok ? x.json() : null)).catch(() => null);
      const tr: (string | null)[] = r?.translations || [];
      chunk.forEach((orig, j) => {
        const en = tr[j];
        for (const el of list.filter((e) => e.dataset.o === orig)) {
          el.removeAttribute("data-tr");
          el.classList.remove("tr-pending");
          if (!en || en.toLowerCase() === orig.toLowerCase()) continue;
          const fold2 = (x: string) => x.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
          // "Poza Rica (rich pool)": the name is kept, so only the meaning needs adding
          el.innerHTML = fold2(en).startsWith(fold2(orig))
            ? `${esc(orig)} <span class="tr-mean" title="Literal meaning (machine translation)">${esc(en.slice(orig.length).trim())}</span>`
            : `${esc(en)} <span class="tr-orig" title="As published (${esc(lang)}); English by machine translation">${esc(orig)}</span>`;
        }
      });
    }
  }
}
