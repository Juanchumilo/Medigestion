from flask import Flask, render_template, request, redirect,flash,session,url_for, jsonify
from db import get_connection
import bcrypt,os, random, pymysql, smtplib,string, jwt
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import date,datetime,timedelta,timezone
import funciones_adicionales as fun_ad
from email.message import EmailMessage
from functools import wraps
from dotenv import load_dotenv

load_dotenv()

EMAIL_USER = os.getenv("EMAIL_USER")
EMAIL_PASS = os.getenv("EMAIL_PASS")

#Dia actual
hoy=date.today().isoformat() 


LLAVE_JWT = os.getenv("JWT_SECRET")



app=Flask(__name__)
app.secret_key = os.getenv("app.sk")
#Tiempo de gracia del Session
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=60)



########################################################      FUNCIONES      ##########################################################################################
def generar_codigo():
    return ''.join(random.choices(string.digits, k=6))

def enviar_codigo_email(destinatario, codigo):
    msg = EmailMessage()
    msg['Subject'] = 'Recuperación de contraseña - MediGestión'
    msg['From'] = EMAIL_USER
    msg['To'] = destinatario

    msg.set_content(f"""
Hola,

Tu código de recuperación es:

{codigo}

Si no solicitaste este código, ignora este mensaje.

MediGestión
""")

    with smtplib.SMTP_SSL('smtp.gmail.com', 465) as smtp:
        smtp.login(EMAIL_USER, EMAIL_PASS)
        smtp.send_message(msg)

def obtener_slots_libres(fecha_str):
    from datetime import datetime, timedelta

    # 1. Determinar día de la semana (0-6)
    fecha_obj = datetime.strptime(fecha_str, "%Y-%m-%d")
    dia_semana = fecha_obj.weekday()

    conn = get_connection()
    cursor = conn.cursor()

    # 2. SQL CORREGIDO A TU ESTRUCTURA REAL (image_9b759c.png)
    sql = """
        SELECT m.id, m.nombre, m.apellido, 
        hm.hora_ingreso, hm.hora_ingreso_tp, 
        hm.hora_salida, hm.hora_salida_tp
        FROM medicos m
        JOIN horario_dias hd ON hd.medico_id = m.id
        JOIN horario_medicos hm ON hm.medico_id = m.id
        WHERE hd.dia_semana = %s
        """
    cursor.execute(sql, (dia_semana,))
    medicos_del_dia = cursor.fetchall()

    # 3. Buscar citas que YA existen para ese día
    cursor.execute("SELECT medico_id, hora FROM citas WHERE fecha = %s", (fecha_str,))
    citas_existentes = cursor.fetchall()
    
    # Creamos un conjunto de "médico_id:hora"
    ocupados = set()
    for c in citas_existentes:
        if c['hora'] is not None:
            # Tomamos solo los primeros 5 caracteres "HH:MM" de la cita
            hora_limpia = str(c['hora'])[:5] 
            ocupados.add(f"{c['medico_id']}:{hora_limpia}")

    slots_finales = set() 

    # --- Traductor de tu formato INT + ENUM a formato de 24h ---
    def convertir_a_24h(hora_int, tp):
        h = int(hora_int)
        # Convertir PM a formato 24h (excepto las 12 PM que es mediodía)
        if tp == 'PM' and h != 12:
            h += 12
        # Convertir 12 AM a las 00 horas
        elif tp == 'AM' and h == 12:
            h = 0
        return f"{h:02d}:00:00"
    # -----------------------------------------------------------

    # 4. Generar slots de 30 min
    for med in medicos_del_dia:
        # Validación: Si falta el número o el AM/PM, lo saltamos
        if med['hora_ingreso'] is None or med['hora_salida'] is None:
            continue

        # Usamos el traductor
        ingreso_str = convertir_a_24h(med['hora_ingreso'], med['hora_ingreso_tp'])
        salida_str = convertir_a_24h(med['hora_salida'], med['hora_salida_tp'])

        h_inicio = datetime.strptime(ingreso_str, "%H:%M:%S")
        h_fin = datetime.strptime(salida_str, "%H:%M:%S")
        
        # Turno de medianoche
        if h_fin <= h_inicio:
            h_fin += timedelta(days=1)
        
        actual = h_inicio
        while actual < h_fin:
            hora_formateada = actual.strftime("%H:%M")
            if f"{med['id']}:{hora_formateada}" not in ocupados:
                slots_finales.add(hora_formateada)
            actual += timedelta(minutes=30)

    cursor.close()
    conn.close()
    return sorted(list(slots_finales))

def token_requerido(f):
    @wraps(f)
    def decorador(*args, **kwargs):
        token = None

        # 1. Buscamos el token en los Headers
        if 'Authorization' in request.headers:
            # El formato estándar
            auth_header = request.headers['Authorization']
            partes = auth_header.split(" ")
            if len(partes) == 2 and partes[0] == "Bearer":
                token = partes[1]

        # 2. Si no hay token
        if not token:
            return jsonify({'status': 'error', 'mensaje': 'Falta el token de autorización, acceso denegado'}), 401

        # 3. Si hay token
        try:
            datos_token = jwt.decode(token, LLAVE_JWT, algorithms=["HS256"])
            # 'datos_token' ahora contiene el diccionario que armamos en el Login (id_usuario, rol, exp)
            
        except jwt.ExpiredSignatureError:
            return jsonify({'status': 'error', 'mensaje': 'El token ha expirado, vuelve a iniciar sesión'}), 401
        except jwt.InvalidTokenError:
            return jsonify({'status': 'error', 'mensaje': 'Token inválido o corrupto'}), 401

        # 4. Si todo está perfecto, dejamos que la función original se ejecute
        return f(datos_token, *args, **kwargs)
    
    return decorador




########################################################    PAGINAS AUTH    ########################################################

@app.route('/api/verificar_token', methods=['GET'])
@token_requerido
def check_token(usuario_actual):
    return jsonify({
        'status': 'success'
    }), 200



#----> Index 
@app.route('/')
def index():
    return render_template('auth/index.html')



#----> Ingresar
@app.route('/ingresar', methods=['GET', 'POST'])
def ingresar():
    if request.method == 'POST':
        correo = request.form['email']
        password = request.form['password'].encode()

        conn = get_connection()
        if conn is None:
            flash("El servicio no está disponible en este momento. Intenta más tarde.")
            return render_template("auth/login.html")
        cursor = conn.cursor() 
        
        # Buscar si es paciente
        sql = "SELECT * FROM pacientes WHERE email=%s"
        cursor.execute(sql, (correo,))
        usuario = cursor.fetchone()

        if usuario:
            hashed_password = usuario['password'].encode() if isinstance(usuario['password'], str) else usuario['password']
            # Verificar contraseña
            if  bcrypt.checkpw(password, hashed_password):
                session['usuario'] = {
                    'id': usuario['id'],
                    'nombre': usuario['nombre'],
                    'apellido': usuario['apellido'],
                    'email': usuario['email'],
                    'cita_en_proceso':int()
                }
                session.permanent = True
                cursor.close()
                conn.close()
                return redirect(f"/paciente/{usuario['id']}")
        cursor.close()
        conn.close()

        # Buscar si es medico
        conn = get_connection()
        cursor = conn.cursor()

        sql = "SELECT * FROM medicos WHERE email=%s"
        cursor.execute(sql, (correo,))
        usuario = cursor.fetchone()

        if usuario: 
            hashed_password = usuario['password'].encode() if isinstance(usuario['password'], str) else usuario['password']  

            # Verificar contraseña
            if bcrypt.checkpw(password, hashed_password):
                session['usuario'] = {
                    'id': usuario['id'],
                    'nombre': usuario['nombre'],
                    'apellido': usuario['apellido'],
                    'email': usuario['email']
                }
                cursor.close()
                conn.close()
                return redirect(f"/medico/{usuario['id']}")
        cursor.close()
        conn.close()
        
        # Buscar si es admin
        conn = get_connection()
        cursor = conn.cursor()

        sql = "SELECT * FROM admintb WHERE email=%s"
        cursor.execute(sql, (correo,))
        usuario = cursor.fetchone()

        if usuario:
            hashed_password = usuario['password'].encode() if isinstance(usuario['password'], str) else usuario['password']  

            # Verificar contraseña
            if bcrypt.checkpw(password, hashed_password):
                session['usuario'] = {
                    'id': usuario['id'],
                    'nombre': usuario['nombre'],
                    'apellido': usuario['apellido'],
                    'email': usuario['email']
                }
                cursor.close()
                conn.close()
                return redirect(f"/admin/{usuario['id']}")
        # Si no coincide email o contraseña:
        flash("Correo o contraseña incorrectos")
        cursor.close()
        conn.close()

    return render_template('auth/ingresar.html')



#----> Registrarse
@app.route('/registrarse', methods=['GET','POST'])
def registrarse():
    if request.method=='POST':
        if request.form['password']==request.form['confirm_password']:
            nombre=request.form['name'].strip().upper()
            apellido=request.form['last_name'].strip().upper()
            email=request.form['email']
            fecha_nacimiento=request.form['birthdate']
            telefono=request.form['phone']
            tipo_documento=request.form['tipo-documento']
            documento=request.form['documento']
            rh=request.form['rh']
            genero=request.form['genero']
            password=bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt())

            conn=get_connection()
            cursor=conn.cursor()
            try:
                cursor.execute('INSERT INTO pacientes (nombre,apellido,email,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero,password) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(nombre,apellido,email,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero,password))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                error_msg = str(e)

                if "pacientes.telefono" in error_msg:
                    flash("El teléfono ingresado ya está registrado.", "error")

                elif "pacientes.email" in error_msg:
                    flash("El correo ingresado ya está registrado.", "error")

                elif "pacientes.documento" in error_msg:
                    flash("El documento ingresado ya está registrado.", "error")

                else:
                    flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                return redirect(url_for("registrarse"))

            finally:
                cursor.close()
                conn.close()
            flash('Usuario registrado correctamente')
            return redirect(url_for('ingresar'))
        else:
            flash('Las contraseñas no coinciden')
    return render_template('auth/registrarse.html')



#----> Forgot Password 
@app.route('/forgotpassword',methods=['GET','POST'])
def forgotpassword():

    if request.method == 'POST':
        paso = request.form.get('paso')

        # PASO 1: validar correo
        if paso == 'correo':
            email = request.form['email']

            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute('SELECT id FROM pacientes WHERE email = %s',(email,))
            usuario = cursor.fetchone()

            if not usuario:
                flash('No existe una cuenta asociada a ese correo', 'error')
                return redirect(url_for('forgotpassword'))

            codigo = generar_codigo()

            # guardar en session
            session['reset_email'] = email
            session['reset_codigo'] = codigo

            enviar_codigo_email(email, codigo)

            return render_template('auth/forgotpassword.html',mostrar_codigo=True,email=email,primera=False)
        # PASO 2: validar código
        elif paso == 'codigo':
            codigo = request.form['codigo'].strip()

            if codigo != session.get('reset_codigo'):
                flash('Código incorrecto', 'error')
                return redirect(url_for('forgotpassword'))

            return render_template('auth/forgotpassword.html',mostrar_password=True,email=session['reset_email'])
        
        # PASO 3: Establecer nueva contraseña
        elif paso == 'new-password':
            if request.form['new-password']==request.form['confirm-password']:
                #Verificacion con la password actual
                email=session.get('reset_email')
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute('SELECT * FROM pacientes WHERE email=%s',(email))
                usuario=cursor.fetchone()
                conn.close()
                cursor.close()
                password_ingresada = request.form['new-password'].encode()
                password_actual_hash = usuario['password'].encode() if isinstance(usuario['password'], str) else usuario['password']

                if bcrypt.checkpw(password_ingresada, password_actual_hash):
                    flash('La contraseña debe ser diferente a la que ya está registrada','error')
                    return render_template('auth/forgotpassword.html',mostrar_password=True,email=session['reset_email'])
                
                else:
                    conn=get_connection()
                    cursor=conn.cursor()
                    password_nueva = bcrypt.hashpw(request.form['new-password'].encode(), bcrypt.gensalt())
                    cursor.execute('UPDATE pacientes SET password=%s WHERE email=%s',(password_nueva,email))
                    conn.commit()
                    conn.close()
                    cursor.close()

                    flash('Su contraseña ha sido restablecida correctamente')
                    return redirect('ingresar')

    return render_template('auth/forgotpassword.html', primera=True)



#--------> Logout
@app.route('/logout')
def logout():
    session.clear()   
    return redirect('/')


########################################################    PAGINAS USUARIOS   ########################################################

#Paciente ===================================================================>
@app.route('/paciente/<int:id>', methods=['GET','POST'])
def paciente(id):
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403  
    
    #Horarios Medicos
    conn= get_connection()
    cursor= conn.cursor()
    cursor.execute("SELECT m.nombre,m.apellido,h.id AS horario_id,h.hora_ingreso,h.hora_ingreso_tp,h.hora_salida,h.hora_salida_tp,h.horario FROM horario_medicos h JOIN medicos m ON h.medico_id = m.id;")
    horarios=cursor.fetchall()
    conn.close()
    cursor.close()

    #Ejecutar el Buscar despues del POST
    codigo = request.args.get("codigo")  # viene de la búsqueda
    cita_datos = None
    if codigo:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM citas WHERE id = %s", (codigo,))
        cita_datos = cursor.fetchone()
        if session['usuario']['id']==cita_datos['paciente_id']:
            cursor.close()
            conn.close()
        
            return render_template("paciente/paciente.html", cita_datos=cita_datos,session=session)
        else:
            flash('No tiene una cita registrada a su nombre con ese Código','cita')

    
    #Form Gestion de Citas
    if request.method == 'POST': 
        accion = request.form["accion"]
        conn=get_connection()
        cursor=conn.cursor()

        # ---------- ACCIÓN BUSCAR ----------
        if accion == "buscar":
            id_codigo = request.form["codigo_cita"]
            if id_codigo:
                return redirect(url_for('paciente', id=id, codigo=id_codigo))
            else:
                flash('Para Buscar una Cita, debe indicar el Código de la Cita','cita')


        # ---------- ACCIÓN CREAR ----------
        if accion == "crear":
            cursor=get_connection().cursor()
            fecha_str = request.form["fecha"]
            cursor.execute('SELECT COUNT(*) FROM citas WHERE fecha=%s',(fecha_str))
            citas_diarias= cursor.fetchall()[0]
            cursor.close()

            #Conteo de citas actuales
            if len(citas_diarias) < len(fun_ad.config()):
                hora_str = request.form["hora_cita"]
                motivo = request.form["motivo_cita"].capitalize()

                if fecha_str and hora_str and motivo:

                    # 2) convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
                    try:
                        fecha_obj = datetime.strptime(fecha_str, "%Y-%m-%d")
                        dia_semana = fecha_obj.weekday()
                    except Exception as e:
                        flash("Formato de fecha inválido",'cita')
                        return redirect(url_for('paciente', id=id))

                        
                    #Consultar medicos para ese dia en especifico (se elige uno aleatoriamente dentro de los disponibles para ese dia)
                    sql_medicos = """
                    SELECT m.id, m.nombre, m.apellido
                    FROM medicos m
                    JOIN horario_dias hd ON hd.medico_id = m.id
                    WHERE hd.dia_semana = %s
                    """
                    conn=get_connection()
                    cursor=conn.cursor()
                    cursor.execute(sql_medicos, (dia_semana,))
                    medicos = cursor.fetchall()
                    cursor.close(); conn.close()

                    if not medicos:
                        flash("No hay médicos que trabajen ese día",'cita')
                        return redirect(url_for('paciente', id=id))

                    # excluir médicos ya ocupados en ESA fecha y hora 
                    sql_ocupados = """
                    SELECT medico_id FROM citas
                    WHERE fecha = %s AND hora = %s
                    """
                    conn=get_connection()
                    cursor=conn.cursor()
                    cursor.execute(sql_ocupados, (fecha_str, hora_str))
                    ocupados_raw = cursor.fetchall()
                    cursor.close(); conn.close()
                    ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

                    disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

                    if not disponibles:
                        flash("Ese día/hora no quedan médicos disponibles",'cita')
                        return redirect(url_for('paciente', id=id))

                    # Elegir aleatoriamente uno entre los medicos disponibles
                    medico_elegido = random.choice(disponibles)

                    #Crear cita (el consultorio sera establecido de manera aleatoria tambien)
                    conn=get_connection()
                    cursor=conn.cursor()
                    cursor.execute("INSERT INTO citas (paciente_id, fecha,hora, motivo,consultorio,medico_id,observaciones) VALUES (%s,%s, %s, %s, %s, %s,%s) ", (id,fecha_str, hora_str, motivo,random.randint(1,3),medico_elegido['id'],'N/A'))
                    conn.commit()
                    conn.close()
                    cursor.close()


                    conn=get_connection()
                    cursor=conn.cursor()
                    cursor.execute("""
                        SELECT * FROM citas 
                        WHERE paciente_id=%s 
                        AND hora=%s 
                        AND motivo=%s 
                        AND medico_id=%s
                    """, (id, hora_str, motivo, medico_elegido['id']))

                    session['cita_en_proceso']=cursor.fetchone()
                    conn.close()
                    cursor.close()

                    return redirect(url_for('efectuarpago', id=id))
                else:
                    flash('Necesita completar todos los campos para crear una cita. A excepcion de: Código de Cita','cita')
            else:
                flash('Se alcanzó el número máximo de citas diarias, Por favor escoga otra fecha para la cita','cita')
                return redirect(url_for('paciente', id=session['usuario']['id']))

    return render_template("paciente/paciente.html", horarios=horarios, hoy=hoy)



#Medico ==========================================================================>
@app.route('/medico/<int:id>',methods=['GET','POST'])
def medico(id):
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403  

    # Session Exitoso

    #Horario Actual
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute("SELECT * FROM horario_medicos WHERE medico_id=%s",(id))
    horario=cursor.fetchone()
    conn.close()
    cursor.close()

    if request.method=='POST':
        if request.form['busqueda']=='False':
            hora_ingreso=request.form['hora_ingreso']
            hora_ingreso_tp=request.form['hora_ingreso_tp']
            hora_salida=request.form['hora_salida']
            hora_salida_tp=request.form['hora_salida_tp']
            horario=request.form['horario']

            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute("UPDATE horario_medicos SET hora_ingreso=%s,hora_ingreso_tp=%s,hora_salida=%s,hora_salida_tp=%s,horario=%s WHERE medico_id=%s",(hora_ingreso,hora_ingreso_tp,hora_salida,hora_salida_tp,horario,id))
            conn.commit()

            conn.close()
            cursor.close()

            flash('Horario Actualizado Correctamente','horario')
            return redirect(url_for('medico',id=id))
        if request.form['busqueda']=='True':
            fecha=request.form['fecha']

            sql = """
                SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio,
                    p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
                    m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
                FROM citas c
                JOIN pacientes p ON c.paciente_id = p.id
                JOIN medicos m ON c.medico_id = m.id
                WHERE c.fecha=%s 
                """


            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute(sql, (fecha))  
            busqueda=cursor.fetchall()
            conn.close()
            cursor.close()

            if not busqueda:
                flash('No existen citas en esa fecha','reporte')

            return render_template("medico/medico.html",horario=horario,busqueda=busqueda)
        
        if request.form['busqueda']=='reset':
            return redirect(url_for('medico',id=id))

    #Gestionar Reportes

    sql = """
    SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio,
        p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
        m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
    FROM citas c
    JOIN pacientes p ON c.paciente_id = p.id
    JOIN medicos m ON c.medico_id = m.id
    WHERE c.medico_id = %s 
    """


    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute(sql, (id))  
    cita_detalles = cursor.fetchall()   
    cursor.close()
    conn.close()



    return render_template("medico/medico.html",horario=horario,cita_detalles=cita_detalles)



#Admin ================================================================================>
@app.route('/admin/<int:id>', methods=['GET','POST'])
def admin(id):

    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403  

    # ===== PAGINACIÓN =====
    pagina = request.args.get('pagina', 1, type=int)
    por_pagina = 5
    offset = (pagina - 1) * por_pagina

    # ------ Horarios Médicos ------
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT m.nombre, m.apellido, h.id AS horario_id, h.hora_ingreso, 
        h.hora_ingreso_tp, h.hora_salida, h.hora_salida_tp, h.horario 
        FROM horario_medicos h 
        JOIN medicos m ON h.medico_id = m.id;
    """)
    horarios = cursor.fetchall()
    conn.close()
    cursor.close()

    # ------ Pacientes con paginación ------
    conn = get_connection()
    cursor = conn.cursor()

    # Contar total
    cursor.execute("SELECT COUNT(*) AS total FROM pacientes")
    total_pacientes = cursor.fetchone()['total']

    # Página actual
    cursor.execute("""
        SELECT id,nombre, apellido, email
        FROM pacientes
        LIMIT %s OFFSET %s
    """, (por_pagina, offset))
    pacientes = cursor.fetchall()

    conn.close()
    cursor.close()

    hay_mas = pagina * por_pagina < total_pacientes

    # ------ Médicos ------

    # ===== MEDICOS PAGINACIÓN =====
    pagina_medicos = request.args.get('pagina_medicos', 1, type=int)
    por_pagina = 5
    offset = (pagina_medicos - 1) * por_pagina
    # ------ Medicos con paginación ------
    conn = get_connection()
    cursor = conn.cursor()

    # Contar total
    cursor.execute("SELECT COUNT(*) AS total FROM medicos")
    total_medicos = cursor.fetchone()['total']

    # Página actual
    cursor.execute("""
        SELECT id,nombre, apellido, email
        FROM medicos
        LIMIT %s OFFSET %s
    """, (por_pagina, offset))
    medicos = cursor.fetchall()

    conn.close()
    cursor.close()

    hay_mas_medicos = pagina_medicos * por_pagina < total_medicos


    #-------Gestionar citas---------

    # ===== SEGUNDA PAGINACIÓN =====
    paginacita = request.args.get('paginacita', 1, type=int)
    por_pagina_2 = 5
    offset_citas = (paginacita - 1) * por_pagina_2

    # ------ Citas con paginación ------
    conn = get_connection()
    cursor = conn.cursor()

    # Contar total
    cursor.execute("SELECT COUNT(*) AS total FROM citas")
    total_citas = cursor.fetchone()['total']

    # Página actual
    cursor.execute("""
        SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio,c.estado,
        p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
        m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
    FROM citas c
    JOIN pacientes p ON c.paciente_id = p.id
    JOIN medicos m ON c.medico_id = m.id 
        LIMIT %s OFFSET %s
    """, (por_pagina_2, offset_citas))
    citas = cursor.fetchall()

    conn.close()
    cursor.close()

    hay_mas_citas = paginacita * por_pagina_2 < total_citas

    #======= Valores Predeterminados Gestion del Sitema ========#
    config = fun_ad.config()

    #======= UPDATE de valores de Gestion del Sitema ========#
    if request.method=='POST':
        max_usuarios=request.form['max_usuarios']
        max_citas_diarias=request.form['max_citas_diarias']
        notificaciones=request.form['notificaciones']

        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute('UPDATE configuracion_sistema SET max_usuarios=%s,max_citas_diarias=%s,notificaciones=%s WHERE id=%s',(max_usuarios,max_citas_diarias,notificaciones,1))
        conn.commit()
        conn.close()
        cursor.close()

        flash('Sistema Editado correctamente','sistema')
        return redirect(url_for('admin',id=session['usuario']['id']))

    return render_template("""admin/admin.html""",
    horarios=horarios,
    pacientes=pacientes,
    medicos=medicos,
    pagina=pagina,
    pagina_medicos=pagina_medicos,
    hay_mas=hay_mas,
    hay_mas_medicos=hay_mas_medicos, 
    citas=citas,
    paginacita=paginacita,
    hay_mas_citas=hay_mas_citas,
    config=config)




########################################################    PAGINAS COMPLEMENTARIAS   ########################################################


################===PACIENTE===################
#-----> Editar Datos-Pacientes <----------#
@app.route('/editar_datos/paciente/<int:id>', methods=['GET','POST'])
def editar_datos(id):

    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403

    conn= get_connection()
    cursor = conn.cursor()
    

    if request.method == 'GET':
        cursor.execute("SELECT * FROM pacientes WHERE id=%s", (id,))
        paciente_datos = cursor.fetchone()
        cursor.close()
        conn.close()

        return render_template("paciente/editar_datos-paciente.html", paciente_datos=paciente_datos,hoy=hoy)
    
    if request.method=='POST':
        if request.form['password']!=request.form['confirm_password']:
            flash('Las contraseñas no coinciden','datos')
            cursor.close()
            conn.close()
            return redirect(f'/editar_datos/paciente/{id}')
            
        #Editar Datos
        data=[request.form['nombre'].strip().upper(),request.form['apellido'].strip().upper(),request.form['tipo_documento'],request.form['documento'],request.form['birthdate'],request.form['genero'],request.form['phone'],request.form['email'],request.form['rh'],bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt())]
        try:
            cursor.execute("UPDATE pacientes SET nombre=%s,apellido=%s,tipo_documento=%s,documento=%s,fecha_nacimiento=%s,genero=%s,telefono=%s,email=%s,rh=%s,password=%s WHERE id=%s",(data[0],data[1],data[2],data[3],data[4],data[5],data[6],data[7],data[8],data[9],id))
            conn.commit()

        except pymysql.err.IntegrityError as e:
            error_msg = str(e)

            if "pacientes.telefono" in error_msg:
                flash("El teléfono ingresado ya está registrado.", "error")

            elif "pacientes.email" in error_msg:
                flash("El correo ingresado ya está registrado.", "error")

            elif "pacientes.documento" in error_msg:
                flash("El documento ingresado ya está registrado.", "error")

            else:
                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                return redirect(url_for("paciente",id=id))

        finally:
            cursor.close()
            conn.close()

        # ACTUALIZAR LA SESIÓN 
        session['usuario']['nombre'] = data[0]
        session['usuario']['apellido'] = data[1]
        session['usuario']['email'] = data[7]

        flash('Datos del Usuario editados con éxito')
        return redirect(f'/paciente/{id}')

#---------> Editar cita medica-Paciente <----------#
@app.route('/paciente/editar_cita/<int:id>', methods=('GET','POST'))
def editar_cita_paciente(id):
    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')
    
    conn= get_connection()
    cursor= conn.cursor()
    cursor.execute('SELECT * FROM citas WHERE id=%s',(id))
    datos_cita=cursor.fetchone()
    conn.close()
    cursor.close()



    if request.method == 'POST':
        fecha= (request.form['fecha'].replace("/", "-"))
        hora = request.form['hora']
        motivo = request.form['motivo'].capitalize()
        accion=request.form['accion']
        


        # 2) convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
        try:
            fecha_obj = datetime.strptime(fecha, "%Y-%m-%d")
            dia_semana = fecha_obj.weekday()
        except Exception as e:
            flash("Formato de fecha inválido",'error')
            return redirect(url_for('editar_cita_paciente', id=session['usuario']['id']))


        # Si la cita sigue programada → actualizar
        if accion == 'editar':
            conn = get_connection()
            cursor = conn.cursor()

            sql_medicos = """
                    SELECT m.id, m.nombre, m.apellido
                    FROM medicos m
                    JOIN horario_dias hd ON hd.medico_id = m.id
                    WHERE hd.dia_semana = %s
                    """
            cursor.execute(sql_medicos, (dia_semana,))
            medicos = cursor.fetchall()
            cursor.close(); conn.close()

            if not medicos:
                flash("No hay médicos que trabajen ese día",'error')
                return redirect(url_for('editar_cita_paciente', id=session['usuario']['id']))

            # excluir médicos ya ocupados en ESA fecha y hora 
            sql_ocupados = """
            SELECT medico_id FROM citas
            WHERE fecha = %s AND hora = %s
            """
            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute(sql_ocupados, (fecha, hora))
            ocupados_raw = cursor.fetchall()
            cursor.close(); conn.close()
            ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

            disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

            if not disponibles:
                flash("Ese día/hora no quedan médicos disponibles",'error')
                return redirect(url_for('editar_cita_paciente', id=session['usuario']['id']))



            # Editar datos de la cita (solo despues de las anteriores confirmaciones)
            try:
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute('UPDATE citas SET fecha=%s, hora=%s, motivo=%s WHERE id=%s',(fecha, hora, motivo, id))
                conn.commit()
                flash("Cita editada correctamente", "cita")
                return redirect(url_for('paciente', id=session['usuario']['id']))

            except pymysql.err.IntegrityError as e:
                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                return redirect(url_for("paciente",id=session['usuario']['id']))

            finally:
                cursor.close()
                conn.close()
                

        # Si la cita fue cancelada → eliminar
        elif accion == 'eliminar':
            conn = get_connection()
            cursor = conn.cursor()

            try:
                # 1. Eliminar pagos relacionados con la cita
                cursor.execute("DELETE FROM efectuar_pago WHERE cita_pagada = %s", (id,))

                # 2. Eliminar la cita
                cursor.execute("DELETE FROM citas WHERE id = %s", (id,))

                conn.commit()

            except Exception as e:
                conn.rollback()
                flash("Error al eliminar la cita: " + str(e))

            finally:
                cursor.close()
                conn.close()

            flash('Cita eliminada correctamente','cita')
            return redirect(url_for('paciente', id=session['usuario']['id']))
    return render_template('paciente/editar_cita_paciente.html',datos_cita=datos_cita, hoy=hoy)

#-------> Efectuar Pago-Paciente <----------#
@app.route('/paciente/pago/<int:id>', methods=['GET','POST'])
def efectuarpago(id):
    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403
    
    cita = session['cita_en_proceso']
    
    if request.method=='POST':
        cita = session['cita_en_proceso']
        email=request.form['email']
        metodo_pago=request.form['metodo-pago']
        conn=get_connection()
        cursor=conn.cursor()
        
        cursor.execute("INSERT INTO efectuar_pago (email,metodo_pago,paciente,cita_pagada) VALUES (%s,%s,%s,%s)",(email,metodo_pago,id,cita['id']))
        conn.commit()
        conn.close()
        cursor.close()

        flash('Pago y Cita hechos correctamente','cita')
        flash(f'El codigo de su Cita creada es: {cita['id']}','cita')
        return redirect(url_for('paciente', id=id))
    
    return render_template('otros/realizar_pago.html', cita=cita)




################===MEDICO===################
#-----> Editar Datos-Medicos <----------#
@app.route('/editar_datos/medico/<int:id>', methods=['GET','POST'])
def editar_datos_medico(id):

    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403

    conn= get_connection()
    cursor = conn.cursor()
    

    if request.method == 'GET':
        cursor.execute("SELECT * FROM medicos WHERE id=%s", (id,))
        medico_datos = cursor.fetchone()
        cursor.close()
        conn.close()

        return render_template("medico/editar_datos-medico.html", medico_datos=medico_datos)
    
    if request.method=='POST':
        if request.form['password']!=request.form['confirm_password']:
            flash('Las contraseñas no coinciden','datos')
            cursor.close()
            conn.close()
            return redirect(f'editar_datos/medico/{id}')
        
        data=[request.form['name'].strip().upper(),request.form['last_name'].strip().upper(),request.form['phone'],request.form['email'],bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt()),request.form['documento']]


        try:
            cursor.execute("UPDATE medicos SET nombre=%s,apellido=%s,telefono=%s,email=%s,password=%s,documento=%s WHERE id=%s",(data[0],data[1],data[2],data[3],data[4],data[5],id))
            conn.commit()

        except pymysql.err.IntegrityError as e:
            error_msg = str(e)

            if "medicos.telefono" in error_msg:
                flash("El teléfono ingresado ya está registrado.", "error")

            elif "medicos.email" in error_msg:
                flash("El correo ingresado ya está registrado.", "error")

            elif "medicos.documento" in error_msg:
                flash("El documento ingresado ya está registrado.", "error")

            else:
                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

            return redirect(url_for("editar_datos_medico",id=id))

        finally:
            cursor.close()
            conn.close()


        # ACTUALIZAR LA SESIÓN 
        session['usuario']['nombre'] = data[0]
        session['usuario']['apellido'] = data[1]
        session['usuario']['email'] = data[3]

        flash('Datos del Usuario editados con éxito','editar_datos')
        return redirect(f'/medico/{session['usuario']['id']}')

#-------> Generar Reportes-Medico <----------#
@app.route('/medico/reporte/<int:id>', methods=['GET','POST'])
def medico_reporte(id):
    if 'usuario' not in session:
        return redirect('/ingresar')
    
    conn=get_connection()
    cursor=conn.cursor()
    sql = """
    SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio, c.observaciones,
        p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
        m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
    FROM citas c
    JOIN pacientes p ON c.paciente_id = p.id
    JOIN medicos m ON c.medico_id = m.id
    WHERE c.id = %s 
    """
    cursor.execute(sql,id)
    cita=cursor.fetchone()
    conn.close()
    cursor.close()


    if request.method=='POST':
        motivo=request.form['motivo-cita'].capitalize()
        observaciones=request.form['observaciones']
        estado='Completada'

        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute("UPDATE citas SET motivo=%s,observaciones=%s,estado=%s WHERE id=%s",(motivo,observaciones,estado,id))
        conn.commit()
        conn.close()
        cursor.close()


        flash('Reporte generado con exito','reporte')
        return redirect(url_for('medico',id=cita['medico_id']))

    return render_template('medico/reportes.html', cita=cita)




################===ADMIN===################
#-----> Editar Datos-Admin <----------#
@app.route('/editar_datos/admin/<int:id>', methods=['GET','POST'])
def editar_datos_admin(id):

    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403
    
    conn=get_connection()
    cursor=conn.cursor()


    if request.method == 'GET':
        cursor.execute("SELECT * FROM admintb WHERE id=%s", (id,))
        admin_datos = cursor.fetchone()
        cursor.close()
        conn.close()

        return render_template("admin/editar_datos-admin.html", admin_datos=admin_datos)

    if request.method=='POST':
        if request.form['password']!=request.form['confirm_password']:
            flash('Las contraseñas no coinciden','datos')
            cursor.close()
            conn.close()
            return redirect(f'/editar_datos/admin/{id}')
        

        data=[request.form['name'].strip().upper(),request.form['last_name'].strip().upper(),request.form['email'],bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt())]

        try:
            cursor.execute("UPDATE admintb SET nombre=%s,apellido=%s,email=%s,password=%s WHERE id=%s",(data[0],data[1],data[2],data[3],id))
            conn.commit()

        except pymysql.err.IntegrityError as e:
            error_msg = str(e)

            if "admintb.email" in error_msg:
                flash("El correo ingresado ya está registrado.", "error")

            else:
                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

            return redirect(url_for("editar_datos_admin",id=id))

        finally:
            cursor.close()
            conn.close()

        flash('Datos del Usuario editados con éxito','editar_datos')
        return redirect(f'/admin/{id}')

#-------> Gestion de Usuarios_paciente-Admin <----------#
@app.route('/admin/gestion-usuarios/paciente/<int:id>', methods=['GET','POST'])
def gestion_usuarios_paciente(id):
    if 'usuario' not in session:
        return redirect('/ingresar')
    
    #===== Valores Predeterminados ======
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute('SELECT * FROM pacientes WHERE id=%s',(id))
    datos=cursor.fetchone()
    conn.close()
    cursor.close()

    if request.method=='POST':
        if request.form['password'] == request.form['confirm_password']:
            nombre=request.form['nombre'].strip().upper()
            apellido=request.form['apellido'].strip().upper()
            tipo_documento=request.form['tipo_documento']
            documento=request.form['documento']
            birthdate=request.form['birthdate']
            genero=request.form['genero']
            telefono=request.form['telefono']
            email=request.form['email']
            rh=request.form['rh']
            password=bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt())

            sql='UPDATE pacientes SET nombre=%s,apellido=%s,tipo_documento=%s,documento=%s,fecha_nacimiento=%s,genero=%s,telefono=%s,email=%s,rh=%s,password=%s WHERE id=%s'

            conn=get_connection()
            cursor=conn.cursor()

            try:
                cursor.execute(sql,(nombre,apellido,tipo_documento,documento,birthdate,genero,telefono,email,rh,password,id))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                error_msg = str(e)

                if "pacientes.telefono" in error_msg:
                    flash("El teléfono ingresado ya está registrado.", "error")

                elif "pacientes.email" in error_msg:
                    flash("El correo ingresado ya está registrado.", "error")

                elif "pacientes.documento" in error_msg:
                    flash("El documento ingresado ya está registrado.", "error")

                else:
                    flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                return redirect(url_for("gestion_usuarios_paciente", id=id))

            finally:
                cursor.close()
                conn.close()

            flash('Usuario Editado con éxito','usuario')
            return redirect(url_for('admin', id=session['usuario']['id']))
        
        else:
            flash('Las contraseñas ingresadas no coinciden')
            return redirect(url_for('gestion_usuario_paciente',id=id))


    return render_template('admin/gestion_usuarios_paciente.html',datos=datos,hoy=hoy)

#-------> Gestion de Usuarios_medico-Admin <----------#
@app.route('/admin/gestion-usuarios/medico/<int:id>', methods=['GET','POST'])
def gestion_usuarios_medico(id):
    if 'usuario' not in session:
        return redirect('/ingresar')
    
    #===== Valores Predeterminados ======
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute('SELECT * FROM medicos WHERE id=%s',(id))
    datos=cursor.fetchone()
    conn.close()
    cursor.close()

    if request.method=='POST':
        if request.form['password'] == request.form['confirm_password']:
            nombre=request.form['nombre'].strip().upper()
            apellido=request.form['apellido'].strip().upper()
            documento=request.form['documento']
            telefono=request.form['telefono']
            email=request.form['email']
            password=bcrypt.hashpw(request.form['password'].encode(), bcrypt.gensalt())

            sql='UPDATE medicos SET nombre=%s,apellido=%s,documento=%s,telefono=%s,email=%s,password=%s WHERE id=%s'

            conn=get_connection()
            cursor=conn.cursor()

            try:
                cursor.execute(sql,(nombre,apellido,documento,telefono,email,password,id))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                error_msg = str(e)

                if "medicos.telefono" in error_msg:
                    flash("El teléfono ingresado ya está registrado.", "error")

                elif "medicos.email" in error_msg:
                    flash("El correo ingresado ya está registrado.", "error")

                elif "medicos.documento" in error_msg:
                    flash("El documento ingresado ya está registrado.", "error")

                else:
                    flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                return redirect(url_for("gestion_usuarios_medico",id=id))

            finally:
                cursor.close()
                conn.close()

            flash('Usuario Editado con éxito','usuario')
            return redirect(url_for('admin', id=session['usuario']['id']))
        
        else:
            flash('Las contraseñas ingresadas no coinciden')
            return redirect(url_for('gestion_usuario_paciente',id=id))


    return render_template('admin/gestion_usuarios_medico.html',datos=datos,hoy=hoy)

#-------> Gestion de Citas-Admin <----------#
@app.route('/admin/gestionar-cita/<int:id>', methods=['GET','POST'])
def gestionar_cita(id):
    if 'usuario' not in session:
        return redirect('/ingresar')
    

    #====== Valores predefinidos ======#
    conn=get_connection()
    cursor=conn.cursor()
    sql = """
    SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio, c.observaciones,
        p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
        m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
    FROM citas c
    JOIN pacientes p ON c.paciente_id = p.id
    JOIN medicos m ON c.medico_id = m.id
    WHERE c.id = %s 
    """

    cursor.execute(sql,(id))
    datos_cita=cursor.fetchone()
    conn.close()
    cursor.close()

    #====== Lista de Pacientes ======#
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute('SELECT pacientes.nombre,pacientes.apellido,pacientes.id FROM pacientes')
    pacientes=cursor.fetchall()
    conn.close()
    cursor.close()

    #====== Lista de Medicos ======#
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute('SELECT medicos.nombre,medicos.apellido,medicos.id FROM medicos')
    medicos=cursor.fetchall()
    conn.close()
    cursor.close()

    #====== Lista de Consultorios ======#
    conn=get_connection()
    cursor=conn.cursor()
    cursor.execute('SELECT consultorio.nombre,consultorio.id FROM consultorio')
    consultorios=cursor.fetchall()
    conn.close()
    cursor.close()

    if request.method=='POST':
        accion = request.form["accion"]
        if accion == 'editar':
            paciente_seleccionado=request.form['paciente_seleccionado']
            medico_seleccionado=request.form['medico_seleccionado']
            consultorio_seleccionado=request.form['consultorio_seleccionado']
            fecha=(request.form['fecha'].replace("/", "-"))
            hora=request.form['hora']
            motivo=request.form['motivo'].capitalize()
            observaciones=request.form['observaciones']

            # 2) convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
            try:
                fecha_obj = datetime.strptime(fecha, "%Y-%m-%d")
                dia_semana = fecha_obj.weekday()
            except Exception as e:
                flash("Formato de fecha inválido",'error')
                return redirect(url_for('gestionar_cita', id=id))

            conn = get_connection()
            cursor = conn.cursor()

            sql_medicos = """
                    SELECT m.id, m.nombre, m.apellido
                    FROM medicos m
                    JOIN horario_dias hd ON hd.medico_id = m.id
                    WHERE hd.dia_semana = %s
                    """
            cursor.execute(sql_medicos, (dia_semana,))
            medicos = cursor.fetchall()
            cursor.close(); conn.close()

            if not medicos:
                flash("No hay médicos que trabajen ese día",'error')
                return redirect(url_for('gestionar_cita', id=id))

            # excluir médicos ya ocupados en ESA fecha y hora 
            sql_ocupados = """
            SELECT medico_id FROM citas
            WHERE fecha = %s AND hora = %s
            """
            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute(sql_ocupados, (fecha, hora))
            ocupados_raw = cursor.fetchall()
            cursor.close(); conn.close()
            ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

            disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

            if not disponibles:
                flash("Ese día/hora no quedan médicos disponibles",'error')
                return redirect(url_for('gestionar_cita', id=id))
            

            # Editar datos de la cita (solo despues de las anteriores confirmaciones)
            try:
                sql='UPDATE citas SET paciente_id=%s,medico_id=%s,consultorio=%s,motivo=%s,fecha=%s,hora=%s,observaciones=%s WHERE id=%s'
                cursor.execute(sql,(paciente_seleccionado,medico_seleccionado,consultorio_seleccionado,motivo,fecha,hora,observaciones,id))
                conn.commit()

            except pymysql.err.IntegrityError as e:

                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")
                return redirect(url_for("gestionar_cita",id=id))

            finally:
                cursor.close()
                conn.close()

            flash('Cita Editada Correctamente')
            return redirect(url_for('admin', id=session['usuario']['id']))
        elif accion=='eliminar':
            conn = get_connection()
            cursor = conn.cursor()

            try:
                # 1. Eliminar pagos relacionados con la cita
                cursor.execute("DELETE FROM efectuar_pago WHERE cita_pagada = %s", (id,))

                # 2. Eliminar la cita
                cursor.execute("DELETE FROM citas WHERE id = %s", (id,))

                conn.commit()
                flash("Cita eliminada correctamente")

            except Exception as e:
                conn.rollback()
                flash("Error al eliminar la cita: " + str(e))

            finally:
                cursor.close()
                conn.close()

            return redirect(url_for('admin', id=session['usuario']['id']))

    return render_template('admin/gestionar_cita.html',datos_cita=datos_cita,pacientes=pacientes,medicos=medicos,consultorios=consultorios)

#-------> Creacion de Usuarios-Admin <----------#
@app.route('/admin/crear-usuario/<int:id>',methods=['GET','POST'])
def crear_usuario(id):
    # Verificar sesión
    if 'usuario' not in session:
        return redirect('/ingresar')

    if session['usuario']['id'] != id:
        return "Acceso no autorizado", 403


    tipo_usuario = request.args.get('tipo_usuario')

    if request.method == 'POST':
        accion = request.form.get('accion')

        if accion == 'eleccion' and not tipo_usuario:
            tipo_usuario = request.form.get('tipo_usuario')
            return redirect(url_for('crear_usuario',id=session['usuario']['id'],tipo_usuario=tipo_usuario))

        else:
            if tipo_usuario=='pacientes':
                if request.form['usuario']=='crear_paciente':
                    if request.form['p_password']==request.form['p_confirm_password']:
                        nombre=request.form['p_nombre'].strip().upper()
                        apellido=request.form['p_apellido'].strip().upper()
                        email=request.form['p_email']
                        password= bcrypt.hashpw(request.form['p_password'].encode(), bcrypt.gensalt())
                        fecha_nacimiento=request.form['p_birthdate']
                        telefono=request.form['p_telefono']
                        tipo_documento=request.form['p_tipo_documento']
                        documento=request.form['p_documento']
                        rh=request.form['p_rh']
                        genero=request.form['p_genero']

                        conn=get_connection()
                        cursor=conn.cursor()
                        sql='INSERT INTO pacientes (nombre,apellido,email,password,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)'


                        try:
                            cursor.execute(sql,(nombre,apellido,email,password,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero))
                            conn.commit()
                            cursor.close()
                            conn.close()

                        except pymysql.err.IntegrityError as e:
                            error_msg = str(e)

                            if "pacientes.telefono" in error_msg:
                                flash("El teléfono ingresado ya está registrado.", "error")

                            elif "pacientes.email" in error_msg:
                                flash("El correo ingresado ya está registrado.", "error")

                            elif "pacientes.documento" in error_msg:
                                flash("El documento ingresado ya está registrado.", "error")

                            else:
                                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                            return redirect(url_for("crear_usuario",id=session['usuario']['id']))


                        flash('Usuario - Paciente creado exitosamente','usuario')
                        return redirect(url_for('admin',id=session['usuario']['id']))

            elif tipo_usuario=='medicos':
                if request.form['usuario']=='crear_medico':
                    if request.form['m_password']==request.form['m_confirm_password']:
                        nombre=request.form['m_nombre'].strip().upper()
                        apellido=request.form['m_apellido'].strip().upper()
                        email=request.form['m_email']
                        password= bcrypt.hashpw(request.form['m_password'].encode(), bcrypt.gensalt())
                        telefono=request.form['m_telefono']
                        documento=request.form['m_documento']

                        conn=get_connection()
                        cursor=conn.cursor()

                        sql='INSERT INTO medicos (nombre,apellido,email,password,telefono,documento) VALUES (%s,%s,%s,%s,%s,%s)'

                        try:
                            cursor.execute(sql,(nombre,apellido,email,password,telefono,documento))
                            conn.commit()
                            cursor.close()
                            conn.close()

                        except pymysql.err.IntegrityError as e:
                            error_msg = str(e)

                            if "medicos.telefono" in error_msg:
                                flash("El teléfono ingresado ya está registrado.", "error")

                            elif "medicos.email" in error_msg:
                                flash("El correo ingresado ya está registrado.", "error")

                            elif "medicos.documento" in error_msg:
                                flash("El documento ingresado ya está registrado.", "error")

                            else:
                                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                            return redirect(url_for("crear_usuario",id=session['usuario']['id']))


                        flash('Usuario - Medico creado exitosamente','usuario')
                        return redirect(url_for('admin',id=session['usuario']['id']))

            elif tipo_usuario=='admintb':
                if request.form['usuario']=='crear_admin':
                    if request.form['a_password']==request.form['a_confirm_password']:
                        nombre=request.form['a_nombre'].strip().upper()
                        apellido=request.form['a_apellido'].strip().upper()
                        email=request.form['a_email']
                        password=bcrypt.hashpw(request.form['a_password'].encode(), bcrypt.gensalt())

                        sql='INSERT INTO admintb (nombre,apellido,email,password) VALUES (%s,%s,%s,%s)'
                        conn=get_connection()
                        cursor=conn.cursor()

                        try:
                            cursor.execute(sql,(nombre,apellido,email,password))
                            conn.commit()
                            cursor.close()
                            conn.close()

                        except pymysql.err.IntegrityError as e:
                            error_msg = str(e)

                            if "admintb.telefono" in error_msg:
                                flash("El teléfono ingresado ya está registrado.", "error")

                            elif "admintb.email" in error_msg:
                                flash("El correo ingresado ya está registrado.", "error")

                            elif "admintb.documento" in error_msg:
                                flash("El documento ingresado ya está registrado.", "error")

                            else:
                                flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                            return redirect(url_for("crear_usuario",id=session['usuario']['id']))


                        flash('Usuario - Admin creado exitosamente','usuario')
                        return redirect(url_for('admin',id=session['usuario']['id']))

    return render_template('admin/crear_usuario.html',tipo_usuario=tipo_usuario,hoy=hoy)





########################################################    PAGINAS ADICIONALES    ########################################################
#------> Ayuda Al Cliente <----------#
@app.route('/atencion_cliente',methods=('GET','POST'))
def atencion_cliente():
    if request.method=='POST':
        nombre = request.form['nombre'].strip().upper()
        correo = request.form['email']
        motivo = request.form['motivo']
        mensaje = request.form['mensaje'].capitalize()

        # Crear contenido del correo
        asunto = f"Nuevo mensaje de soporte - {motivo}"
        cuerpo = f"""
        Has recibido un nuevo mensaje desde MediGestión:

        Nombre: {nombre}
        Correo: {correo}
        Motivo: {motivo}
        Mensaje:
        {mensaje}
        """

        # Construir correo
        msg = MIMEMultipart()
        msg['From'] = EMAIL_USER
        msg['To'] = EMAIL_USER
        msg['Subject'] = asunto
        msg.attach(MIMEText(cuerpo, 'plain'))

        # Enviar correo con SMTP
        try:
            server = smtplib.SMTP('smtp.gmail.com', 587)
            server.starttls()
            server.login(EMAIL_USER, EMAIL_PASS)
            server.sendmail(EMAIL_USER, EMAIL_USER, msg.as_string())
            server.quit()

            flash("Mensaje enviado correctamente. Te contactaremos pronto.")
        except Exception as e:
            print("Error enviando correo:", e)
            flash("Hubo un error enviando el mensaje.")

    return render_template('otros/atencion_cliente.html')

#--------> Error 404 <----------#
@app.errorhandler(404)
def page_not_found(e):
    return render_template("otros/404.html"), 404





########################################################    API's (¡¡¡¡Aún no se implementan!!!!)   ######################################################################

################===   GET   ===#################

#------> API Consultar Horas Disponibles para Crear una Cita <----------#
@app.route('/api/horas_disponibles', methods=['GET'])
def api_horas_disponibles():
    #Se recibe la fecha
    fecha_str = request.args.get('fecha')
    
    if not fecha_str:
        return jsonify({
            "status": "error", 
            "mensaje": "Debes enviar una fecha válida"
        }), 400
        
    try:
        horas = obtener_slots_libres(fecha_str=fecha_str)
        
        #Devuelves JSON con éxito
        return jsonify({
            "status": "success",
            "fecha_consultada": fecha_str,
            "horas_libres": horas
        }), 200
        
    except Exception as e:
        #Por si la base de datos falla o la fecha tiene mal formato
        return jsonify({
            "status": "error",
            "mensaje": str(e)
        }), 500


#------> API Consultar Citas Medicas <----------#
@app.route('/api/cita/consultar', methods=['GET'])
@token_requerido
def buscar_cita():
    datos_recibidos=request.get_json()
    datos_interfaz=datos_recibidos.get('datos_interfaz')
    
    cursor=get_connection().cursor()
    cursor.execute('SELECT * FROM citas WHERE id_paciente=%s',(datos_interfaz['id']))
    citas=cursor.fetchall()
    cursor.close()
    return jsonify({
        'status':'success',
        'citas': citas
    }), 200


#------> API Horarios Medicos <----------#
@app.route('/api/horarios_medicos', methods=['GET'])
@token_requerido
def api_horarios():
    conn= get_connection()
    cursor= conn.cursor()
    cursor.execute("SELECT m.nombre,m.apellido,h.id AS horario_id,h.hora_ingreso,h.hora_ingreso_tp,h.hora_salida,h.hora_salida_tp,h.horario FROM horario_medicos h JOIN medicos m ON h.medico_id = m.id;")
    horarios_medicos=cursor.fetchall()
    conn.close()
    return jsonify(horarios_medicos), 200




################===   POST   ===################

#------> API Crear Cita Medica <----------#
@app.route('/api/cita/crear', methods=['POST'])
@token_requerido
def api_crear_cita(datos_token):
    datos_recibidos = request.get_json()
    id = datos_token.get('id_usuario')
    fecha_str = datos_recibidos.get('fecha')
    hora_str = datos_recibidos.get('hora')
    motivo = datos_recibidos.get('motivo').capitalize()
    datos_interfaz=datos_recibidos.get('datos_interfaz')

    # Api ajustada para si el admin es quien usa la api 
    # (mismo funcionamiento al de paciente a excepcion de la posibilidad de escoger tanto medico,consultorio y paciente)
    if datos_interfaz['rol_asignado']=='admintb':
        consultorio=datos_recibidos.get('consultorio')
        medico_escogido=datos_recibidos.get('medico_escogido')

        if len(citas_diarias) < len(fun_ad.config()):

            if fecha_str and hora_str and motivo:

                if not fecha_str or not hora_str:
                    return jsonify({
                        'status': 'error',
                        'mensaje':'Fecha y hora obligatorias'
                    }), 401
                
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute("INSERT INTO citas (paciente_id, fecha,hora, motivo,consultorio,medico_id,observaciones) VALUES (%s,%s, %s, %s, %s, %s,%s) ", (id,fecha_str, hora_str, motivo,consultorio,medico_escogido,motivo))
                conn.commit()
                conn.close()
                cursor.close()


                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute("""
                    SELECT * FROM citas 
                    WHERE paciente_id=%s 
                    AND hora=%s 
                    AND motivo=%s 
                    AND medico_id=%s
                """, (id, hora_str, motivo, medico_elegido['id']))

                cita_creada =cursor.fetchone()
                conn.close()
                cursor.close()
        else:
            return jsonify({
                'status':'error',
                'mensaje':'Ya existe un maximo de citas diarias para esa fecha, por favor elija otra'
            }), 400

        if cita_creada:
            return jsonify({
                "status": "success",
                "mensaje": "Cita agendada correctamente",
                "id_cita": cita_creada['id']
            }), 201
        else:
            return jsonify({
                "status": "error",
                "mensaje": "Cita no creada correctamente, intente nuevamente"
            }), 400


    # --- Proceso de verificacion (medicos disponibles, citas maximas) ---
    cursor=get_connection().cursor()
    cursor.execute('SELECT COUNT(*) FROM citas WHERE fecha=%s',(fecha_str))
    citas_diarias= cursor.fetchall()[0]
    cursor.close()

    # Conteo de citas actuales
    if len(citas_diarias) < len(fun_ad.config()):

        if fecha_str and hora_str and motivo:

            if not fecha_str or not hora_str:
                return jsonify({
                    'status': 'error',
                    'mensaje':'Fecha y hora obligatorias'
                }), 401

            # Convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
            try:
                fecha_obj = datetime.strptime(fecha_str, "%Y-%m-%d")
                dia_semana = fecha_obj.weekday()
            except Exception as e:
                return jsonify({
                    'status': 'error',
                    'mensaje': str(e)
                }), 415

                
            # Consultar medicos para ese dia en especifico (se elige uno aleatoriamente dentro de los disponibles para ese dia)
            sql_medicos = """
            SELECT m.id, m.nombre, m.apellido
            FROM medicos m
            JOIN horario_dias hd ON hd.medico_id = m.id
            WHERE hd.dia_semana = %s
            """
            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute(sql_medicos, (dia_semana,))
            medicos = cursor.fetchall()
            cursor.close(); conn.close()

            if not medicos:
                return jsonify({
                    'status': 'error',
                    'mensaje':'Medicos no disponibles para esa fecha'
                }), 400

            # Excluir médicos ya ocupados en esa fecha y hora 
            sql_ocupados = """
            SELECT medico_id FROM citas
            WHERE fecha = %s AND hora = %s
            """
            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute(sql_ocupados, (fecha_str, hora_str))
            ocupados_raw = cursor.fetchall()
            cursor.close(); conn.close()
            ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

            disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

            if not disponibles:
                return jsonify({
                    'status': 'error',
                    'mensaje':'Medicos no disponibles para ese dia/hora'
                }), 400

            # Elegir aleatoriamente uno entre los medicos disponibles
            medico_elegido = random.choice(disponibles)

            # Crear cita (el consultorio sera establecido de manera aleatoria tambien)
            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute("INSERT INTO citas (paciente_id, fecha,hora, motivo,consultorio,medico_id,observaciones) VALUES (%s,%s, %s, %s, %s, %s,%s) ", (id,fecha_str, hora_str, motivo,random.randint(1,3),medico_elegido['id'],'N/A'))
            conn.commit()
            conn.close()
            cursor.close()


            conn=get_connection()
            cursor=conn.cursor()
            cursor.execute("""
                SELECT * FROM citas 
                WHERE paciente_id=%s 
                AND hora=%s 
                AND motivo=%s 
                AND medico_id=%s
            """, (id, hora_str, motivo, medico_elegido['id']))

            cita_creada =cursor.fetchone()
            conn.close()
            cursor.close()

    else:
        return jsonify({
            'status':'error',
            'mensaje':'Ya existe un maximo de citas diarias para esa fecha, por favor elija otra'
        }), 400

    if cita_creada:
        return jsonify({
            "status": "success",
            "mensaje": "Cita agendada correctamente",
            "id_cita": cita_creada['id']
        }), 201
    else:
        return jsonify({
            "status": "error",
            "mensaje": "Cita no creada correctamente, intente nuevamente"
        }), 400


#------> API Inicio de Sesion <----------#
@app.route('/api/login', methods=['POST'])
def api_login():
    credenciales = request.get_json()

    # Verificacion de envio de credenciales
    if not credenciales or not credenciales.get('correo') or not credenciales.get('password'):
        return jsonify({
            'status': 'error', 
            'mensaje': 'Faltan datos'
            }), 400
    
    correo = credenciales.get('correo')
    password = credenciales.get('password').encode()

    # Comprobacion de conexion con la DB
    try:
        conn=get_connection()
        cursor=conn.cursor()
    except Exception as e:
        return jsonify({
            'status':'error',
            'mensaje':str(e)
        }), 503
    
    usuario = None
    rol_asignado = None

    # Buscar en las tablas secuencialmente
    # Si no lo encuentra en pacientes, busca en médicos. Si no, en admins.
    cursor.execute("SELECT * FROM pacientes WHERE email=%s", (correo,))
    usuario = cursor.fetchone()
    if usuario:
        rol_asignado = 'pacientes'
        
    if not usuario:
        cursor.execute("SELECT * FROM medicos WHERE email=%s", (correo,))
        usuario = cursor.fetchone()
        if usuario:
            rol_asignado = 'medicos'

    if not usuario:
        cursor.execute("SELECT * FROM admintb WHERE email=%s", (correo,))
        usuario = cursor.fetchone()
        if usuario:
            rol_asignado = 'admintb'

    cursor.close()
    conn.close()

    # Si después de buscar en las 3 tablas no existe, lo rechazamos
    if not usuario:
        return jsonify({
            'status':'error', 
            'mensaje':'Correo o contraseña incorrecta'
            }), 401

    # Si existe, verificamos la contraseña
    hashed_password = usuario['password'].encode() if isinstance(usuario['password'], str) else usuario['password']

    if bcrypt.checkpw(password, hashed_password):
        # Generamos el token
        datos_token = {
            "id_usuario": usuario['id'],
            "rol": rol_asignado,  
            "exp": datetime.now(timezone.utc) + timedelta(days=1)
        }
        
        datos_interfaz = {
            'id': usuario['id'],
            # Usamos .get() por si la tabla de admins no tiene la columna 'nombre'
            'nombre': usuario['nombre'], 
            'apellido': usuario['apellido'],
            'email': usuario['email'],
            'rol': rol_asignado
        }
        
        token_generado = jwt.encode(datos_token, LLAVE_JWT, algorithm="HS256")
        
        return jsonify({
            'status': 'success',
            'mensaje': f'Bienvenido, {rol_asignado}',
            'token': token_generado,
            'datos': datos_interfaz
        }), 200

    else:
        # Contraseña incorrecta
        return jsonify({
            'status':'error', 
            'mensaje':'Correo o contraseña incorrecta'
            }), 401


#------> API Efectuar Pago <----------#
@app.route('/api/cita/pago', methods=['POST'])
@token_requerido
def api_efectuar_pago():
    datos_recibidos=request.get_json()
    id=datos_recibidos.get('paciente_id')
    id_cita=datos_recibidos.get('id_cita')
    
    email=datos_recibidos.get('email')
    metodo_pago=datos_recibidos.get('metodo_pago')
    conn=get_connection()
    cursor=conn.cursor()

    cursor.execute("INSERT INTO efectuar_pago (email,metodo_pago,paciente,cita_pagada) VALUES (%s,%s,%s,%s)",(email,metodo_pago,id,id_cita))
    conn.commit()
    conn.close()
    cursor.close()

    flash('Pago y Cita hechos correctamente','cita')
    flash(f'El codigo de su Cita creada es: {id_cita}','cita')
    return jsonify({
        'status':'success',
        'mensaje':f'Pago y Cita hechos correctamente, El código de su cita es:{id_cita}'
    }), 201


#------> API Editar Datos Usuario <----------#
@app.route('/api/editar/usuario', methods=['GET','POST'])
@token_requerido
def api_editar_usuario():
    datos_recibidos=request.get_json()
    data=datos_recibidos.get('data')
    rol=datos_recibidos.get('rol_asignado')
    id=datos_recibidos.get('id')

    if request.method== 'GET':
        cursor=get_connection().cursor()
        cursor.execute(f'SELECT * FROM {rol} WHERE id=%s',(id))
        datos=cursor.fetchone()
        cursor.close()

        return jsonify({
            'status':'success',
            'datos': datos
        }), 200

    if request.method=='POST':

        if datos_recibidos.get('password') != datos_recibidos.get('confirm_password'):
            return jsonify({
                'statis':'error',
                'mensaje':'Las contraseñas no coinciden'
            }), 401
        
        # Opcion 1. el post es de parte del admin
        if rol=='admintb':
            try:
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute("UPDATE admintb SET nombre=%s,apellido=%s,email=%s,password=%s WHERE id=%s",(data[0].strip().upper(),data[1].strip().upper(),data[2],data[3],id))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                error_msg = str(e)

                if "admintb.email" in error_msg:
                    return jsonify({
                        'status':'error',
                        'mensaje': 'El correo ingresado ya esta registrado a otra cuenta'
                    }), 401
                else:
                    return jsonify({
                        'status':'error',
                        'mensaje': str(e)
                    }), 400
            finally:
                cursor.close()
                conn.close()
        
        # Opcion 2. el post es de parte del paciente
        elif rol=='pacientes':
            try:
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute("UPDATE pacientes SET nombre=%s,apellido=%s,tipo_documento=%s,documento=%s,fecha_nacimiento=%s,genero=%s,telefono=%s,email=%s,rh=%s,password=%s WHERE id=%s",(data[0].strip().upper(),data[1].strip().upper(),data[2],data[3],data[4],data[5],data[6],data[7],data[8],data[9],id))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                e=str(e)
                if "pacientes.telefono" in e:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El teléfono ingresado ya está registrado'
                    }), 401

                elif "pacientes.email" in e:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El correo ingresado ya está registrado'
                    }), 401

                elif "pacientes.documento" in e:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El documento ingresado ya está registrado'
                    }), 401

                else:
                    return jsonify({
                        'status':'error',
                        'mensaje':str(e)
                    }), 400
            finally:
                cursor.close()
                conn.close()

        # Opcion 3. el post es de parte del medico
        elif rol=='medicos':
            try:
                cursor.execute("UPDATE medicos SET nombre=%s,apellido=%s,telefono=%s,email=%s,password=%s,documento=%s WHERE id=%s",(data[0].strip().upper(),data[1].strip().upper(),data[2],data[3],data[4],data[5],id))
                conn.commit()

            except pymysql.err.IntegrityError as e:
                error_msg = str(e)

                if "medicos.telefono" in error_msg:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El teléfono ingresado ya está registrado'
                    }), 401

                elif "medicos.email" in error_msg:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El correo ingresado ya está registrado'
                    }), 401

                elif "medicos.documento" in error_msg:
                    return jsonify({
                        'status':'error',
                        'mensaje':'El documento ingresado ya está registrado'
                    }), 401

                else:
                    return jsonify({
                        'status':'error',
                        'mensaje': error_msg
                    }), 400
            finally:
                cursor.close()
                conn.close()
            
        return jsonify({
            'status':'success',
            'mensaje':'Datos editados con éxito'
        }), 201


#------> API Atencion al Cliente <---------#
@app.route('/api/atencion_cliente', methods=['POST'])
def api_atencion_cliente():
    datos_recibidos=request.get_json()
    nombre = datos_recibidos.get('nombre').strip().upper()
    correo = datos_recibidos.get('correo')
    motivo = datos_recibidos.get('motivo')
    mensaje = datos_recibidos.get('mensaje').capitalize()

    # Crear contenido del correo
    asunto = f"Nuevo mensaje de soporte - {motivo}"
    cuerpo = f"""
    Has recibido un nuevo mensaje desde MediGestión:

    Nombre: {nombre}
    Correo: {correo}
    Motivo: {motivo}
    Mensaje:
    {mensaje}
    """

    # Construir correo
    msg = MIMEMultipart()
    msg['From'] = EMAIL_USER
    msg['To'] = EMAIL_USER
    msg['Subject'] = asunto
    msg.attach(MIMEText(cuerpo, 'plain'))

    # Enviar correo con SMTP
    try:
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(EMAIL_USER, EMAIL_PASS)
        server.sendmail(EMAIL_USER, EMAIL_USER, msg.as_string())
        server.quit()

        return jsonify({
            'status':'success',
            'mensaje':'Mensaje enviado exitosamente'
        }), 200
    except Exception as e:
        return jsonify({
            'status':'error',
            'mensaje':f'Error enviando correo: {str(e)}'
        }), 500


#------> API Registrarse <---------#
@app.route('/api/regitrarse', methods=['POST'])
def api_registrarse():
    datos_recibidos=request.get_json()
    if datos_recibidos.get('password')==datos_recibidos.get('confirm_password'):
        nombre=datos_recibidos.get('name').strip().upper()
        apellido=datos_recibidos.get('last_name').strip().upper()
        email=datos_recibidos.get('email')
        fecha_nacimiento=datos_recibidos.get('birthdate')
        telefono=datos_recibidos.get('phone')
        tipo_documento=datos_recibidos.get('tipo_documento')
        documento=datos_recibidos.get('documento')
        rh=datos_recibidos.get('rh')
        genero=datos_recibidos.get('genero')
        password=bcrypt.hashpw(datos_recibidos.get('password').encode(), bcrypt.gensalt())

        conn=get_connection()
        cursor=conn.cursor()
        try:
            cursor.execute('INSERT INTO pacientes (nombre,apellido,email,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero,password) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(nombre,apellido,email,fecha_nacimiento,telefono,tipo_documento,documento,rh,genero,password))
            conn.commit()

        except pymysql.err.IntegrityError as e:
            error_msg = str(e)

            if "pacientes.telefono" in error_msg:
                return jsonify({
                    'status':'error',
                    'mensaje':'El teléfono ingresado ya está registrado'
                }), 401

            elif "pacientes.email" in error_msg:
                return jsonify({
                    'status':'error',
                    'mensaje':'El correo ingresado ya está registrado'
                }), 401

            elif "pacientes.documento" in error_msg:
                return jsonify({
                    'status':'error',
                    'mensaje':'El documento ingresado ya está registrado'
                }), 401

            else:
                return jsonify({
                    'status':'error',
                    'mensaje': error_msg
                }), 400

        finally:
            cursor.close()
            conn.close()

        return jsonify({
                    'status':'success',
                    'mensaje':'Paciente registrado correctamente'
                }), 201
    else:
        return jsonify({
                'status':'error',
                'mensaje':'El las contraseñas no coinciden'
            }), 401


#------> API Forgot Password <---------#
@app.route('/api/forgot_password', methods=['POST'])
def api_forgot_password():
    datos_recibidos=request.get_json()
    paso = datos_recibidos.get('paso')

    # PASO 1: validar correo ##########
    if paso == 'correo':
        email = datos_recibidos.get('email')

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM pacientes WHERE email = %s',(email,))
        usuario = cursor.fetchone()
        conn.close()
        cursor.close()

        if not usuario:
            return jsonify({
                'status':'error',
                'mensaje':'No existe una cuenta asociada a ese correo'
            }), 401

        #Se envia en codigo al correo
        codigo = generar_codigo()
        fecha=datetime.now() + datetime.timedelta(minutes=15)

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute('INSERT INTO recuperacion_pass codigo=%s,expiracion=%s WHERE email=%s',(codigo,fecha,email))
        conn.commit()
        conn.close()
        cursor.close()

        enviar_codigo_email(email, codigo)

        return jsonify({
            'status':'success',
            'mensaje':'Paso 1',
            'mostrar_codigo': True,
            'email': email,
            'primera': False
        }), 200
    

    # PASO 2: validar código ############
    elif paso == 'codigo':
        codigo = datos_recibidos.get('codigo').strip()
        email = datos_recibidos.get('email')

        #Consultamos el codigo en la db para luego verificarlo
        cursor=get_connection().cursor()
        cursor.execute('SELECT * FROM recuperacion_pass WHERE codigo=%s',(codigo))


        if not cursor.fetchone() and cursor.fetchone()['expiracion']<datetime.now():
            return jsonify({
                'status':'error',
                'mensaje':'Código Incorrecto o caducado'
            }), 401

        return jsonify({
            'status':'success',
            'mensaje':'Codigo validado correctamente',
            'mostrar_password': True,
            'email': email
        }), 200
    


    # PASO 3: Establecer nueva contraseña #######
    elif paso == 'new-password':
        if datos_recibidos.get('new-password') == datos_recibidos.get('confirm_password'):
            conn=get_connection()
            cursor=conn.cursor()
            password_nueva = bcrypt.hashpw(datos_recibidos.get('new-password').encode(), bcrypt.gensalt())
            cursor.execute('UPDATE pacientes SET password=%s WHERE email=%s',(password_nueva,email))
            conn.commit()
            conn.close()
            cursor.close()

            return jsonify({
                'status':'success',
                'mensaje':'Su contraseña ha sido restablecida correctamente'
            }), 201


#------> API Cambiar Horario Medicos <---------#
@app.route('/api/horario_medicos/editar', methods=['GET','POST'])
@token_requerido
def api_horario_medicos_editar():
    try:
        conn=get_connection()
        cursor=conn.cursor()
    except Exception as e:
        return jsonify({
            'status':'error',
            'mensaje':str(e)
        }), 500
    
    # Buscar Horario actual del medico
    datos_recibidos=request.get_json()
    cursor.execute("SELECT * FROM horario_medicos WHERE medico_id=%s",(datos_recibidos.get('id')))
    horario=cursor.fetchone()
    conn.close()
    cursor.close()

    if request.method == 'POST':
        hora_ingreso=datos_recibidos.get('hora_ingreso')
        hora_ingreso_tp=datos_recibidos.get('hora_ingreso_tp')
        hora_salida=datos_recibidos.get('hora_salida')
        hora_salida_tp=datos_recibidos.get('hora_salida_tp')
        horario=datos_recibidos.get('horario')

        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute("UPDATE horario_medicos SET hora_ingreso=%s,hora_ingreso_tp=%s,hora_salida=%s,hora_salida_tp=%s,horario=%s WHERE medico_id=%s",(hora_ingreso,hora_ingreso_tp,hora_salida,hora_salida_tp,horario,id))
        conn.commit()

        conn.close()
        cursor.close()

        return jsonify({
            'status':'success',
            'mensaje':'Horario Actualizado Correctamente'
        }), 201


#------> API Generar Reporte Medico <---------#
@app.route('/api/generar_reporte', methods=['GET','POST'])
@token_requerido
def api_generar_reporte():


    if request.method=='POST':
        motivo=datos_recibidos.get('motivo').capitalize()
        observaciones=datos_recibidos.get('observaciones')
        estado='Completada'

        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute("UPDATE citas SET motivo=%s,observaciones=%s,estado=%s WHERE id=%s",(motivo,observaciones,estado,id))
        conn.commit()
        conn.close()
        cursor.close()


        flash('Reporte generado con exito','reporte')

        return jsonify({
            'status':'success',
            'mensaje':'Reporte Generado con Éxito'
        }), 201

    datos_recibidos=request.get_json()
    id=datos_recibidos.get('id_cita')

    conn=get_connection()
    cursor=conn.cursor()
    sql = """
    SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio, c.observaciones,
        p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
        m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
    FROM citas c
    JOIN pacientes p ON c.paciente_id = p.id
    JOIN medicos m ON c.medico_id = m.id
    WHERE c.id = %s 
    """
    cursor.execute(sql,id)
    cita=cursor.fetchone()
    conn.close()
    cursor.close()

    return jsonify(cita), 200


#------> API Editar Cita Medica <---------#
@app.route('/api/cita/editar', methods=['GET','POST'])
@token_requerido
def api_cita_editar():
    datos_recibidos=request.get_json()
    id=datos_recibidos.get('IdCita')


    if datos_recibidos.get('rol_asignado') == 'pacientes':

        if request.method == 'POST':
            fecha = (datos_recibidos.get('fecha').replace("/", "-"))
            hora = datos_recibidos.get('hora')
            motivo = datos_recibidos.get('motivo').capitalize()
            accion = datos_recibidos.get('accion')
            


            # 2) convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
            try:
                fecha_obj = datetime.strptime(fecha, "%Y-%m-%d")
                dia_semana = fecha_obj.weekday()
            except Exception as e:
                return jsonify({
                    'status':'error',
                    'mensaje': str(e)
                }), 400


            # Si la cita sigue programada → actualizar
            if accion == 'editar':
                conn = get_connection()
                cursor = conn.cursor()

                sql_medicos = """
                        SELECT m.id, m.nombre, m.apellido
                        FROM medicos m
                        JOIN horario_dias hd ON hd.medico_id = m.id
                        WHERE hd.dia_semana = %s
                        """
                cursor.execute(sql_medicos, (dia_semana,))
                medicos = cursor.fetchall()
                cursor.close(); conn.close()

                if not medicos:
                    return jsonify({
                        'status':'error',
                        'mensaje':'No hay médicos que trabajen ese dia'
                    }), 400

                # excluir médicos ya ocupados en ESA fecha y hora 
                sql_ocupados = """
                SELECT medico_id FROM citas
                WHERE fecha = %s AND hora = %s
                """
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute(sql_ocupados, (fecha, hora))
                ocupados_raw = cursor.fetchall()
                cursor.close(); conn.close()
                ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

                disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

                if not disponibles:
                    flash("Ese día/hora no quedan médicos disponibles",'error')
                    return jsonify({
                        'status':'error',
                        'mensaje':'Ese día/hora no habrán médicos disponibles'
                    })



                # Editar datos de la cita (solo despues de las anteriores confirmaciones)
                try:
                    conn=get_connection()
                    cursor=conn.cursor()
                    cursor.execute('UPDATE citas SET fecha=%s, hora=%s, motivo=%s WHERE id=%s',(fecha, hora, motivo, id))
                    conn.commit()
                    flash("Cita editada correctamente", "cita")
                    return redirect(url_for('paciente', id=session['usuario']['id']))

                except pymysql.err.IntegrityError as e:
                    flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")

                    return redirect(url_for("paciente",id=session['usuario']['id']))

                finally:
                    cursor.close()
                    conn.close()
                    

            # Si la cita fue cancelada → eliminar
            elif accion == 'eliminar':
                conn = get_connection()
                cursor = conn.cursor()

                try:
                    # 1. Eliminar pagos relacionados con la cita
                    cursor.execute("DELETE FROM efectuar_pago WHERE cita_pagada = %s", (id,))

                    # 2. Eliminar la cita
                    cursor.execute("DELETE FROM citas WHERE id = %s", (id,))

                    conn.commit()

                except Exception as e:
                    conn.rollback()
                    flash("Error al eliminar la cita: " + str(e))

                finally:
                    cursor.close()
                    conn.close()

                flash('Cita eliminada correctamente','cita')
                return redirect(url_for('paciente', id=session['usuario']['id']))
        # Consultar datos actuales de la cita
        cursor=get_connection().cursor()
        cursor.execute('SELECT * FROM citas WHERE id=%s',(id))
        cita=cursor.fetchone()
        cursor.close()

        return jsonify(cita), 200


    # ===================== Api llamada por un Admin ======================== #
    if datos_recibidos.get('rol_asignado') == 'admintb':

        if request.method=='POST':
            accion = datos_recibidos.get('accion')
            if accion == 'editar':
                paciente_seleccionado=datos_recibidos.get('paciente_seleccionado')
                medico_seleccionado=datos_recibidos.get('medico_seleccionado')
                consultorio_seleccionado=datos_recibidos.get('consultorio_seleccionado')
                fecha=(datos_recibidos.get('fecha').replace("/", "-"))
                hora=datos_recibidos.get('hora')
                motivo=datos_recibidos.get('motivo').capitalize()
                observaciones=datos_recibidos.get('observaciones')

                # 2) convertir la fecha y sacar día de la semana (lunes=0 ... domingo=6)
                try:
                    fecha_obj = datetime.strptime(fecha, "%Y-%m-%d")
                    dia_semana = fecha_obj.weekday()
                except Exception as e:
                    return jsonify({
                        'status':'error',
                        'mensaje':str(e)
                    }), 400

                conn = get_connection()
                cursor = conn.cursor()

                sql_medicos = """
                        SELECT m.id, m.nombre, m.apellido
                        FROM medicos m
                        JOIN horario_dias hd ON hd.medico_id = m.id
                        WHERE hd.dia_semana = %s
                        """
                cursor.execute(sql_medicos, (dia_semana,))
                medicos = cursor.fetchall()
                cursor.close(); conn.close()

                if not medicos:
                    return jsonify({
                        'status':'error',
                        'mensaje':'No hay médicos que trabajen ese día'
                    }), 400

                # excluir médicos ya ocupados en ESA fecha y hora 
                sql_ocupados = """
                SELECT medico_id FROM citas
                WHERE fecha = %s AND hora = %s
                """
                conn=get_connection()
                cursor=conn.cursor()
                cursor.execute(sql_ocupados, (fecha, hora))
                ocupados_raw = cursor.fetchall()
                cursor.close(); conn.close()
                ocupados_ids = {r['medico_id'] for r in ocupados_raw}  # set de ids ocupados

                disponibles = [m for m in medicos if m['id'] not in ocupados_ids]

                if not disponibles:
                    return jsonify({
                        'status':'error',
                        'mensaje':'Ese día/hora no quedan médicos disponibles'
                    }), 400
                

                # Editar datos de la cita (solo despues de las anteriores confirmaciones)
                try:
                    sql='UPDATE citas SET paciente_id=%s,medico_id=%s,consultorio=%s,motivo=%s,fecha=%s,hora=%s,observaciones=%s WHERE id=%s'
                    cursor.execute(sql,(paciente_seleccionado,medico_seleccionado,consultorio_seleccionado,motivo,fecha,hora,observaciones,id))
                    conn.commit()

                except pymysql.err.IntegrityError as e:

                    flash("Ocurrió un error inesperado. Intenta nuevamente.", "error")
                    return jsonify({
                        'status':'error',
                        'mensaje':str(e)
                    }), 500

                finally:
                    cursor.close()
                    conn.close()

                return jsonify({
                        'status':'success',
                        'mensaje':'Cita Editada Correctamente'
                    }), 201
            

            elif accion=='eliminar':
                conn = get_connection()
                cursor = conn.cursor()

                try:
                    # 1. Eliminar pagos relacionados con la cita
                    cursor.execute("DELETE FROM efectuar_pago WHERE cita_pagada = %s", (id,))
                    # 2. Eliminar la cita
                    cursor.execute("DELETE FROM citas WHERE id = %s", (id,))
                    conn.commit()
                except Exception as e:
                    conn.rollback()
                    return jsonify({
                        'status':'error',
                        'mensaje':str(e)
                    }), 500

                finally:
                    cursor.close()
                    conn.close()

                return jsonify({
                        'status':'success',
                        'mensaje':'Cita Eliminada Correctamente'
                    }), 200
        
        #====== Valores predefinidos ['GET'] ======#
        conn=get_connection()
        cursor=conn.cursor()
        sql = """
        SELECT c.id, c.fecha, c.hora, c.motivo, c.estado, c.consultorio, c.observaciones,
            p.id AS paciente_id, p.nombre AS paciente_nombre, p.apellido AS paciente_apellido,
            m.id AS medico_id, m.nombre AS medico_nombre, m.apellido AS medico_apellido
        FROM citas c
        JOIN pacientes p ON c.paciente_id = p.id
        JOIN medicos m ON c.medico_id = m.id
        WHERE c.id = %s 
        """

        cursor.execute(sql,(id))
        datos_cita=cursor.fetchone()
        conn.close()
        cursor.close()

        #====== Lista de Pacientes ======#
        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute('SELECT pacientes.nombre,pacientes.apellido,pacientes.id FROM pacientes')
        pacientes=cursor.fetchall()
        conn.close()
        cursor.close()

        #====== Lista de Medicos ======#
        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute('SELECT medicos.nombre,medicos.apellido,medicos.id FROM medicos')
        medicos=cursor.fetchall()
        conn.close()
        cursor.close()

        #====== Lista de Consultorios ======#
        conn=get_connection()
        cursor=conn.cursor()
        cursor.execute('SELECT consultorio.nombre,consultorio.id FROM consultorio')
        consultorios=cursor.fetchall()
        conn.close()
        cursor.close()

        return jsonify(
            consultorios,
            medicos,
            pacientes,
            datos_cita,
            ), 200


if __name__=='__main__':
    app.run(host='0.0.0.0',port=5000,debug=True)