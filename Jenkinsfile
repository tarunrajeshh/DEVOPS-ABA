pipeline {
    agent any

    environment {
        IMAGE = 'room-board'
        TAG = "${BUILD_NUMBER}"
    }

    stages {
        stage('Checkout') {
            steps { checkout scm }
        }
        stage('Test') {
            steps {
                sh '''
                    python3 -m venv .venv
                    . .venv/bin/activate
                    pip install -r requirements-dev.txt
                    pytest -q
                '''
            }
        }
        stage('Build Docker image') {
            steps { sh 'docker build -t $IMAGE:$TAG .' }
        }
        stage('Deploy to Kubernetes') {
            when { branch 'main' }
            steps {
                sh '''
                    kubectl apply -f k8s/mongodb.yaml
                    kubectl apply -f k8s/room-board.yaml
                    kubectl set image deployment/room-board web=$IMAGE:$TAG
                    kubectl rollout status deployment/room-board --timeout=120s
                '''
            }
        }
    }
    post {
        always { echo "Room Board pipeline ${BUILD_NUMBER}: ${currentBuild.currentResult}" }
    }
}
