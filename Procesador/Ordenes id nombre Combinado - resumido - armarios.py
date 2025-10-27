import os
import json
import csv
import re
import logging
from datetime import datetime
from openai import OpenAI, OpenAIError
from typing import List, Dict, Any, Optional

# 👉 NUEVO
import copy
import difflib

# --- 1. CONFIGURACIÓN INICIAL ⚙️ ---
# Asegúrate de configurar tu API Key como una variable de entorno llamada XAI_API_FALA
API_KEY = os.getenv("XAI_API_FALA")
BASE_URL = "https://api.x.ai/v1"
MODEL_NAME = "grok-3"

# Rutas de los archivos de entrada y salida (¡IMPORTANTE: AJUSTA ESTAS RUTAS!)
INPUT_FILE_PATH = r"D:\OneDrive Falabella\OneDrive - Falabella\BI-HD - Correcciones_VLS\v2.1-BTL-recuperacionCSV\Input\testproductos.txt"
OUTPUT_FILE_PATH = r"D:\OneDrive Falabella\OneDrive - Falabella\BI-HD - Correcciones_VLS\v2.1-BTL-recuperacionCSV\Output\resultados_dimensiones_peso.csv"
ERROR_LOG_FILE = r"D:\OneDrive Falabella\OneDrive - Falabella\BI-HD - Correcciones_VLS\v2.1-BTL-recuperacionCSV\errors.log"
PROGRESS_FILE_PATH = r"D:\OneDrive Falabella\OneDrive - Falabella\BI-HD - Correcciones_VLS\v2.1-BTL-recuperacionCSV\progress.csv"
# Archivo para guardar el progreso

# --- DEDUPE POR NOMBRE (toggles) ---
DEDUP_BY_NAME = True
ALLOW_SIMILAR_NAMES_GROUPING = False  # pon True si quieres agrupar nombres muy parecidos
MIN_NAME_SIMILARITY = 0.94            # umbral 0..1 para considerar "parecidos"

# --- Verificación inicial de la API Key ---
if not API_KEY:
    print("Error: La variable de entorno 'XAI_API_FALA' no está configurada.")
    print("Por favor, configura tu API Key antes de ejecutar el script.")
    input("Presiona Enter para salir...")
    exit()

# --- Crear directorios si no existen ---
os.makedirs(os.path.dirname(ERROR_LOG_FILE), exist_ok=True)
os.makedirs(os.path.dirname(PROGRESS_FILE_PATH), exist_ok=True)

# --- Configuración de logging ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
file_handler = logging.FileHandler(ERROR_LOG_FILE, encoding='utf-8')
file_handler.setLevel(logging.ERROR)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger = logging.getLogger()
# Evitar duplicar handlers si el script se ejecuta en un entorno como Jupyter
if not any(isinstance(h, logging.FileHandler) for h in logger.handlers):
    logger.addHandler(file_handler)

# --- Inicialización del cliente de IA ---
client = OpenAI(
    api_key=API_KEY,
    base_url=BASE_URL,
)

# --- 2. LECTURA, LÓGICA Y MANEJO DE PROGRESO EN CSV ---

def load_progress_from_csv(progress_file: str) -> Dict[str, Any]:
    """Carga los resultados del archivo de progreso CSV si existe y los reconstruye."""
    if not os.path.exists(progress_file):
        return {}
    
    progress_data = {}
    try:
        with open(progress_file, 'r', encoding='utf-8', newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                product_id = row['product_id']
                if product_id not in progress_data:
                    progress_data[product_id] = {
                        "order_id": row['order_id'],
                        "product_id": product_id,
                        "product_name": row['product_name'],
                        "packages": []
                    }
                
                # Reconstruir los datos numéricos de cada paquete
                package = {
                    "ancho": float(row['ancho']),
                    "largo": float(row['largo']),
                    "alto": float(row['alto']),
                    "peso": float(row['peso']) if row.get('peso') not in [None, ''] else None
                }
                progress_data[product_id]['packages'].append(package)
        
        logger.info(f"Archivo de progreso CSV encontrado. Cargando datos de {len(progress_data)} productos.")
    except (IOError, KeyError, ValueError) as e:
        logger.warning(f"No se pudo leer el archivo de progreso CSV. Empezando de cero. Error: {e}")
        return {}
        
    return progress_data

def save_progress_to_csv(progress_file: str, product_data: Dict[str, Any]):
    """Añade los paquetes de un producto procesado al archivo de progreso CSV."""
    fieldnames = ['order_id', 'product_id', 'product_name', 'ancho', 'largo', 'alto', 'peso']
    # Escribir el encabezado solo si el archivo no existe o está vacío
    write_header = not os.path.exists(progress_file) or os.path.getsize(progress_file) == 0
    
    try:
        with open(progress_file, 'a', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            if write_header:
                writer.writeheader()
            
            for package in product_data['packages']:
                row = {
                    'order_id': product_data['order_id'],
                    'product_id': product_data['product_id'],
                    'product_name': product_data['product_name'],
                    'ancho': package['ancho'],
                    'largo': package['largo'],
                    'alto': package['alto'],
                    'peso': package.get('peso')
                }
                writer.writerow(row)
    except IOError as e:
        logger.error(f"¡CRÍTICO! No se pudo guardar el progreso en {progress_file}: {e}")

def read_products(file_path: str) -> List[Dict[str, Any]]:
    """Lee el archivo de texto de productos y lo convierte en una lista de diccionarios."""
    if not os.path.exists(file_path):
        logger.error(f"Archivo no encontrado: {file_path}")
        raise FileNotFoundError(f"Archivo no encontrado: {file_path}")
    
    products = []
    with open(file_path, 'r', encoding='utf-8') as file:
        for i, line in enumerate(file, 1):
            if not line.strip():
                continue
            parts = line.strip().split('\t')
            if len(parts) == 3:
                products.append({'order_id': parts[0], 'product_id': parts[1], 'product_name': parts[2]})
            else:
                logger.warning(f"Línea {i} con formato incorrecto en el archivo de entrada. Se omitirá.")
    return products

def clean_value(value: Any) -> Optional[float]:
    """Limpia y convierte un valor numérico a float."""
    try:
        if value is None:
            return None
        cleaned = re.sub(r'[^\d.]', '', str(value))
        if cleaned.count('.') > 1:
            parts = cleaned.split('.')
            cleaned = parts[0] + '.' + ''.join(parts[1:])
        return float(cleaned) if cleaned else None
    except (ValueError, TypeError):
        return None

def calculate_efficient_stack(packages: List[Dict[str, float]]) -> Dict[str, float]:
    """Calcula las dimensiones eficientes de un grupo de paquetes apilados."""
    if not packages:
        return {"ancho": 0, "largo": 0, "alto": 0}

    valid_packages = [p for p in packages if all(k in p and p[k] is not None for k in ['ancho', 'largo', 'alto'])]
    if not valid_packages:
        return {"ancho": 0, "largo": 0, "alto": 0}

    stacked_ancho = max(p['ancho'] for p in valid_packages)
    stacked_largo = max(p['largo'] for p in valid_packages)
    stacked_alto = sum(p['alto'] for p in valid_packages)
    return {"ancho": stacked_ancho, "largo": stacked_largo, "alto": stacked_alto}

# 👉 NUEVO: normalizador de nombre para usar como clave canónica
def canonicalize_name(name: Optional[str]) -> str:
    """Normaliza el nombre para usarlo como clave canónica (case-insensitive, sin unidades ni adornos)."""
    if not name:
        return ""
    s = name.lower()
    # quita palabras/atributos comunes que no deberían diferenciar SKUs del mismo producto
    s = re.sub(
        r'\b(cm|mm|kg|g|l|lt|litros?|color|negro|blanco|rojo|azul|verde|gris|talla|size|'
        r'pequeño|mediano|grande|xl|xxl|pack|set|nuevo|nueva|edici[oó]n|modelo|mod\.?)\b',
        ' ', s
    )
    # borra medidas embebidas (ej: "50 cm", "1.5 kg")
    s = re.sub(r'\b\d+([.,]\d+)?\s*(cm|mm|kg|g|l|lt|litros?)\b', ' ', s)
    # normaliza signos/puntuación y espacios
    s = s.replace(',', '.')
    s = re.sub(r'[\W_]+', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s

# 👉 NUEVO: (opcional) encontrar nombre similar en cache
def find_similar_key(name_key: str, cache: Dict[str, List[Dict[str, Any]]]) -> Optional[str]:
    """Retorna la clave del cache más parecida a name_key si supera el umbral configurado."""
    if not cache:
        return None
    best_key, best_score = None, 0.0
    for k in cache.keys():
        score = difflib.SequenceMatcher(None, name_key, k).ratio()
        if score > best_score:
            best_key, best_score = k, score
    if best_key and best_score >= MIN_NAME_SIMILARITY:
        return best_key
    return None

# --- 3. CONSULTA A LA INTELIGENCIA ARTIFICIAL ---
# === BLOQUE MODIFICADO ===
def get_product_breakdown(order_id: str, product_id: str, product_name: str, num_attempts: int = 3) -> List[Dict[str, Any]]:
    """Intenta obtener el desglose de paquetes de un producto."""
    reference = product_name or product_id
    
    # --- PROMPT PRIMARIO MODIFICADO ---
    # Se añade énfasis en "EMBALAJE", "en caja" y "desarmado".
    PROMPT_PAQUETES = f"""
    Actúa como un experto en logística para despachos. Tu misión es encontrar las especificaciones de todos los paquetes individuales que componen un producto, listos para ser enviados.
    Producto a analizar:
    - ID del Producto: {product_id}
    - Nombre del Producto: {product_name}
    Tu tarea es:
    1. Buscar en la web la información técnica del producto.
    2. Identificar CADA PAQUETE INDIVIDUAL que se entrega al cliente.
    3. Para CADA paquete, determina sus dimensiones de EMBALAJE (ancho, largo, alto en cm) y su peso (en kg).
    
    IMPORTANTE: Si el producto es un mueble (como un armario, cama, escritorio), DEBES buscar las dimensiones del producto en su caja (desarmado), NO las dimensiones del producto ya ensamblado.
    
    Responde exclusivamente en formato JSON. La estructura DEBE ser:
    {{
      "paquetes": [
        {{
          "ancho_cm": VALOR_NUMERICO,
          "largo_cm": VALOR_NUMERICO,
          "alto_cm": VALOR_NUMERICO,
          "peso_kg": VALOR_NUMERICO
        }}
      ]
    }}
    Si un producto tiene múltiples paquetes, añade más objetos a la lista. Si no encuentras los datos, devuelve una lista de paquetes vacía. No inventes datos.
    """
    for i in range(num_attempts):
        try:
            response = client.chat.completions.create(
                model=MODEL_NAME,
                messages=[{"role": "user", "content": PROMPT_PAQUETES}],
                response_format={"type": "json_object"}
            )
            raw_content = response.choices[0].message.content
            result = json.loads(raw_content)
            packages = result.get("paquetes")
            if isinstance(packages, list) and packages:
                valid_packages = []
                all_packages_valid = True
                for pkg in packages:
                    ancho = clean_value(pkg.get("ancho_cm"))
                    largo = clean_value(pkg.get("largo_cm"))
                    alto = clean_value(pkg.get("alto_cm"))
                    peso = clean_value(pkg.get("peso_kg"))
                    if all(v is not None for v in [ancho, largo, alto, peso]):
                        valid_packages.append({"ancho": ancho, "largo": largo, "alto": alto, "peso": peso})
                    else:
                        all_packages_valid = False
                        break
                if all_packages_valid:
                    logger.info(f"Éxito con prompt primario para '{reference}'.")
                    return valid_packages
        except (json.JSONDecodeError, OpenAIError, Exception) as e:
            logger.warning(f"Intento {i+1} (primario) falló para '{reference}': {e}")
    
    logger.warning(f"Prompt primario falló para '{reference}'. Intentando con el prompt de fallback.")
    
    # --- PROMPT DE FALLBACK MODIFICADO ---
    # Se elimina la petición de "ensamblado" y se pide explícitamente 
    # "dimensiones de envío" o "del paquete". También se añade "peso_kg".
    PROMPT_ESTIMACION = f"""
    Actúa como un tasador experto en logística. Tu tarea es encontrar las dimensiones y peso del producto EN SU EMBALAJE ORIGINAL (en caja, desarmado).
    Producto a analizar:
    - Nombre del Producto: "{product_name}"
    Tu tarea es:
    1. Realiza una búsqueda web para encontrar las "dimensiones de envío" o "dimensiones del paquete" (shipping dimensions / package dimensions) del producto.
    2. NO busques las dimensiones del producto ensamblado. Me interesa el tamaño de la caja.
    3. Determina el ancho, largo, alto (en cm) y peso (en kg) del paquete.
    
    Formato de respuesta OBLIGATORIO (solo JSON):
    {{
      "ancho_cm": VALOR_NUMERICO,
      "largo_cm": VALOR_NUMERICO,
      "alto_cm": VALOR_NUMERICO,
      "peso_kg": VALOR_NUMERICO
    }}
    Si no puedes estimar las dimensiones CONFIABLES del paquete, devuelve valores nulos. No inventes datos.
    """
    for i in range(num_attempts):
        try:
            response = client.chat.completions.create(
                model=MODEL_NAME,
                messages=[{"role": "user", "content": PROMPT_ESTIMACION}],
                response_format={"type": "json_object"}
            )
            raw_content = response.choices[0].message.content
            result = json.loads(raw_content)
            ancho = clean_value(result.get("ancho_cm"))
            largo = clean_value(result.get("largo_cm"))
            alto = clean_value(result.get("alto_cm"))
            
            # --- LÓGICA DE FALLBACK MODIFICADA ---
            # Se añade la captura del peso.
            peso = clean_value(result.get("peso_kg"))
            
            # Sigue considerando éxito si tiene las 3 dimensiones (como el original)
            # pero ahora SÍ incluye el peso si la IA lo encuentra.
            if all(v is not None for v in [ancho, largo, alto]):
                logger.info(f"Éxito con prompt de fallback para '{reference}'.")
                # Ahora 'peso' se pasa correctamente (sea un valor o None)
                return [{"ancho": ancho, "largo": largo, "alto": alto, "peso": peso}]
                
        except (json.JSONDecodeError, OpenAIError, Exception) as e:
            logger.warning(f"Intento {i+1} (fallback) falló para '{reference}': {e}")
            
    raise Exception(f"No se pudieron obtener datos válidos para '{reference}' tras {num_attempts} intentos.")
# === FIN DEL BLOQUE MODIFICADO ===

# --- 4. PROCESAMIENTO PRINCIPAL Y ESCRITURA ---
def process_products(input_path: str, output_path: str) -> List[str]:
    """Orquesta la lectura, procesamiento y guardado de datos."""
    progress_data = load_progress_from_csv(PROGRESS_FILE_PATH)
    processed_ids = set(progress_data.keys())

    # 👉 NUEVO: cache por nombre canónico (sembrado desde progreso)
    name_cache: Dict[str, List[Dict[str, Any]]] = {}
    for _pid, data in progress_data.items():
        name_key = canonicalize_name(data.get('product_name'))
        if name_key and data.get('packages'):
            name_cache[name_key] = copy.deepcopy(data['packages'])
    
    try:
        products = read_products(input_path)
    except FileNotFoundError:
        return [f"El archivo de entrada no existe: {input_path}"]

    errors = []
    total_products_to_process = len(products)
    start_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logger.info(f"Inicio de ejecución: {start_time_str}")
    logger.info(f"Procesando {total_products_to_process} productos de {input_path}")
    logger.info(f"Se encontraron {len(processed_ids)} productos ya procesados en ejecuciones anteriores.")
    
    results_by_order = {}
    for product_id, data in progress_data.items():
        # Recalcular el volumen al cargar
        for pkg in data['packages']:
            pkg['volumen_dm3'] = pkg['ancho'] * pkg['largo'] * pkg['alto'] / 1000
        
        order_id = data['order_id']
        if order_id not in results_by_order:
            results_by_order[order_id] = []
        results_by_order[order_id].append(data)

    for i, product in enumerate(products, 1):
        if product['product_id'] in processed_ids:
            logger.info(f"({i}/{total_products_to_process}) Omitiendo producto ya procesado: '{product['product_name']}'")
            continue
            
        try:
            # 👉 NUEVO: REUSO POR NOMBRE / NOMBRE SIMILAR ANTES DEL LLM
            packages_data = None
            if DEDUP_BY_NAME:
                name_key = canonicalize_name(product.get('product_name'))
                if name_key in name_cache:
                    packages_data = copy.deepcopy(name_cache[name_key])
                    logger.info(f"({i}/{total_products_to_process}) Reuso por nombre exacto: '{product['product_name']}'")
                elif ALLOW_SIMILAR_NAMES_GROUPING and name_key:
                    maybe_key = find_similar_key(name_key, name_cache)
                    if maybe_key:
                        packages_data = copy.deepcopy(name_cache[maybe_key])
                        logger.info(f"({i}/{total_products_to_process}) Reuso por nombre similar: '{product['product_name']}' ~ '{maybe_key}'")

            # Si no hubo reuso, llama al LLM
            if packages_data is None:
                packages_data = get_product_breakdown(product['order_id'], product['product_id'], product['product_name'])

            order_id = product['order_id']
            if order_id not in results_by_order:
                results_by_order[order_id] = []
            
            # Procesar y calcular volumen antes de guardar
            for pkg in packages_data:
                pkg['volumen_dm3'] = pkg['ancho'] * pkg['largo'] * pkg['alto'] / 1000
            
            product_result_data = {
                "order_id": order_id,
                "product_id": product['product_id'],
                "product_name": product['product_name'],
                "packages": packages_data
            }

            # Guardar en el CSV de progreso
            save_progress_to_csv(PROGRESS_FILE_PATH, product_result_data)
            
            # Añadir a la estructura de datos en memoria para el procesamiento final
            results_by_order[order_id].append(product_result_data)
            processed_ids.add(product['product_id'])

            # 👉 NUEVO: actualizar cache por nombre si no existía
            if DEDUP_BY_NAME:
                nk = canonicalize_name(product['product_name'])
                if nk and nk not in name_cache and packages_data:
                    name_cache[nk] = copy.deepcopy(packages_data)
            
            logger.info(f"({i}/{total_products_to_process}) Éxito y guardado: '{product['product_name']}' - {len(packages_data)} paquete(s).")
        except Exception as e:
            error_msg = f"Error procesando '{product['product_name']}' (ID: {product['product_id']}): {e}"
            logger.error(error_msg)
            errors.append(error_msg)

    processed_rows = []
    total_packages_count = 0
    # Obtenemos el total de productos procesados (cargados + nuevos)
    processed_product_count = len(processed_ids)  
    
    for order_id, products_in_order in sorted(results_by_order.items()):
        order_total_weight = 0
        order_total_volume = 0
        order_stacked_dims_components = []
        for product_data in products_in_order:
            packages = product_data['packages']
            total_packages_count += len(packages)
            for pkg_index, package in enumerate(packages, 1):
                row = {
                    "order_id": order_id, "product_id": product_data['product_id'], "Nombre": product_data['product_name'],
                    "Paquete_N": f"{pkg_index} de {len(packages)}", "Ancho(cm)": f"{package['ancho']:.2f}",
                    "Largo(cm)": f"{package['largo']:.2f}", "Alto(cm)": f"{package['alto']:.2f}",
                    "Peso(kg)": f"{package.get('peso'):.2f}" if package.get('peso') is not None else "N/A",
                    "Volumen(dm³)": f"{package['volumen_dm3']:.2f}"
                }
                processed_rows.append(row)
            
            product_weight = sum(p.get('peso', 0) or 0 for p in packages)
            product_volume = sum(p['volumen_dm3'] for p in packages)
            
            if len(packages) > 1:
                stacked_dims = calculate_efficient_stack(packages)
                summary_row = {
                    "order_id": order_id, "product_id": product_data['product_id'], "Nombre": product_data['product_name'],
                    "Paquete_N": "Paquete completo", "Ancho(cm)": f"{stacked_dims['ancho']:.2f}",
                    "Largo(cm)": f"{stacked_dims['largo']:.2f}", "Alto(cm)": f"{stacked_dims['alto']:.2f}",
                    "Peso(kg)": f"{product_weight:.2f}", "Volumen(dm³)": f"{product_volume:.2f}"
                }
                processed_rows.append(summary_row)
                order_stacked_dims_components.append(stacked_dims)
            elif packages:
                order_stacked_dims_components.append(packages[0])
            
            order_total_weight += product_weight
            order_total_volume += product_volume
        
        final_order_dims = calculate_efficient_stack(order_stacked_dims_components)
        order_summary_row = {
            "order_id": order_id, "product_id": "TOTAL ORDEN", "Nombre": "", "Paquete_N": "Total Orden",
            "Ancho(cm)": f"{final_order_dims['ancho']:.2f}", "Largo(cm)": f"{final_order_dims['largo']:.2f}",
            "Alto(cm)": f"{final_order_dims['alto']:.2f}", "Peso(kg)": f"{order_total_weight:.2f}",
            "Volumen(dm³)": f"{order_total_volume:.2f}"
        }
        processed_rows.append(order_summary_row)

    end_time_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logger.info(f"Final de ejecución: {end_time_str}")

    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, 'w', encoding='utf-8', newline='') as csvfile:
            fieldnames = [
                "order_id", "product_id", "Nombre", "Paquete_N", 
                "Ancho(cm)", "Largo(cm)", "Alto(cm)", "Peso(kg)", "Volumen(dm³)"
            ]
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            csvfile.write(f"Hora de inicio,{start_time_str}\n")
            csvfile.write(f"Hora de finalizacion,{end_time_str}\n")
            csvfile.write(f"Total de productos procesados,{processed_product_count}\n")
            csvfile.write(f"Total de paquetes individuales,{total_packages_count}\n")
            csvfile.write(f"Total de productos con error,{len(errors)}\n")
            writer.writeheader()
            writer.writerows(processed_rows)
        logger.info(f"Resultados guardados exitosamente en {output_path}")
        
        # Limpiar el archivo de progreso solo si todo fue exitoso
        try:
            if os.path.exists(PROGRESS_FILE_PATH):
                os.remove(PROGRESS_FILE_PATH)
                logger.info(f"Archivo de progreso '{PROGRESS_FILE_PATH}' eliminado.")
        except OSError as e:
            logger.warning(f"No se pudo eliminar el archivo de progreso: {e}")
            
    except IOError as e:
        error_msg = f"No se pudo escribir en el archivo de salida {output_path}: {e}"
        logger.error(error_msg)
        errors.append(error_msg)
    return errors

# --- 5. EJECUCIÓN FINAL ---
if __name__ == "__main__":
    final_errors = process_products(INPUT_FILE_PATH, OUTPUT_FILE_PATH)
    if final_errors:
        print("\n--- Proceso completado con errores ---")
        print(f"Se registraron {len(final_errors)} errores. Revise el archivo '{ERROR_LOG_FILE}' para más detalles.")
        print(f"NOTA: El progreso se ha guardado en '{PROGRESS_FILE_PATH}'. Puede reanudar la ejecución.")
    else:
        print("\n--- Proceso completado sin errores ---")
    input("\nPresiona Enter para salir...")